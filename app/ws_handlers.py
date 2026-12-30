"""WebSocket connection hub, heartbeat, and typed message dispatch."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

from app.metrics import MoveTiming

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect
from fastapi.websockets import WebSocketState
from pydantic import BaseModel, TypeAdapter, ValidationError

from app.models import (
    ArticlePayload,
    ArticleSlot,
    ArticleSummary,
    AuthMessage,
    AvatarUpdatedMessage,
    BackMessage,
    ClientMessage,
    ConfigUpdatedMessage,
    CountdownStartedMessage,
    ErrorCode,
    ErrorMessage,
    GameStartedMessage,
    LeaveRoomMessage,
    MoveAcceptedMessage,
    MoveMessage,
    PathStepPayload,
    PingMessage,
    PlayAgainMessage,
    PlayerDisqualifiedMessage,
    PlayerEventMessage,
    PlayerProgressMessage,
    PongMessage,
    PrefetchMessage,
    RerollArticleMessage,
    RoomState,
    SetAvatarMessage,
    SetTabRuleMessage,
    StartGameMessage,
    TabHiddenMessage,
    TabSwitchedMessage,
    TabVisibleMessage,
    UpdateConfigMessage,
)
from app import rooms as rooms_mod
from app.rooms import MoveOutcome, RoomError, RoomManager
from app.wiki import CachedArticle, WikiClient, WikiError

HEARTBEAT_INTERVAL_SECONDS = 25.0
RECONNECT_AUTH_TIMEOUT_SECONDS = 5.0
CLIENT_MESSAGE_ADAPTER: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)
LOGGER = logging.getLogger("wikirace.ws")

router = APIRouter()


class ConnectionHub:
    """Tracks live WebSocket connections per room without module-level globals."""

    def __init__(self) -> None:
        self._sockets: dict[str, dict[str, WebSocket]] = {}

    def is_socket_live(self, room_code: str, username: str) -> bool:
        """Return True if an existing socket for (room_code, username) is connected."""
        ws = self._sockets.get(room_code, {}).get(username)
        if ws is None:
            return False
        return (
            ws.client_state == WebSocketState.CONNECTED
            and ws.application_state == WebSocketState.CONNECTED
        )

    def register(self, room_code: str, username: str, websocket: WebSocket) -> None:
        """Associate a player's active WebSocket with a room."""
        self._sockets.setdefault(room_code, {})[username] = websocket

    def unregister_if_current(
        self, room_code: str, username: str, websocket: WebSocket
    ) -> bool:
        """Remove socket only if it is still the registered socket for that player."""
        room_sockets = self._sockets.get(room_code)
        if not room_sockets:
            return False
        if room_sockets.get(username) is not websocket:
            return False
        del room_sockets[username]
        if not room_sockets:
            del self._sockets[room_code]
        return True

    @staticmethod
    async def send_model(websocket: WebSocket, message: BaseModel) -> bool:
        """Send a Pydantic message over a WebSocket; return False if closed."""
        if (
            websocket.client_state != WebSocketState.CONNECTED
            or websocket.application_state != WebSocketState.CONNECTED
        ):
            return False
        try:
            await websocket.send_json(message.model_dump(mode="json"))
            return True
        except Exception:
            return False

    async def send_to_player(
        self, room_code: str, username: str, message: BaseModel
    ) -> bool:
        """Send a Pydantic message to a single player in a room."""
        ws = self._sockets.get(room_code, {}).get(username)
        if ws is None:
            return False
        return await self.send_model(ws, message)

    async def broadcast(
        self,
        room_code: str,
        message: BaseModel,
        exclude: str | None = None,
    ) -> None:
        """Broadcast a Pydantic message to all connected players in a room."""
        room_sockets = list(self._sockets.get(room_code, {}).items())
        if not room_sockets:
            return
        await asyncio.gather(
            *(
                self.send_model(ws, message)
                for user, ws in room_sockets
                if user != exclude
            ),
            return_exceptions=True,
        )


async def _heartbeat_loop(websocket: WebSocket) -> None:
    """Send periodic ping messages every 25s to keep WebSocket connections alive."""
    ping_payload = PingMessage().model_dump(mode="json")
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL_SECONDS)
        if (
            websocket.client_state != WebSocketState.CONNECTED
            or websocket.application_state != WebSocketState.CONNECTED
        ):
            break
        await websocket.send_json(ping_payload)


def _resolve_stylesheets(app_state: Any, fallback: tuple[str, ...]) -> list[str]:
    """Use self-hosted Wikipedia stylesheet URL if ready; otherwise fall back."""
    wiki_css = getattr(app_state, "wiki_stylesheet", None)
    if isinstance(wiki_css, dict) and wiki_css.get("url"):
        return [str(wiki_css["url"])]
    return list(fallback)


async def _prefetch_lobby_start(wiki: WikiClient, title: str) -> None:
    """Warm-cache the lobby start article in the background."""
    with contextlib.suppress(Exception):
        await wiki.get_article(title, priority=False)


async def _run_player_prefetch(
    room_code: str,
    username: str,
    target: str,
    room_manager: RoomManager,
    wiki: WikiClient,
) -> None:
    """Fetch an authorized player prefetch at low priority without any response."""
    try:
        with contextlib.suppress(Exception):
            await wiki.get_article(target, priority=False)
    finally:
        await room_manager.finish_prefetch(room_code, username)


def _spawn_bg_task(app_state: Any, coro: Any) -> None:
    """Schedule a fire-and-forget coroutine while keeping a strong reference."""
    task = asyncio.create_task(coro)
    bg_tasks: set[asyncio.Task[Any]] | None = getattr(app_state, "background_tasks", None)
    if bg_tasks is not None:
        bg_tasks.add(task)
        task.add_done_callback(bg_tasks.discard)


async def _run_race_timeout(
    room_code: str,
    started_at: float,
    room_manager: RoomManager,
    hub: ConnectionHub,
) -> None:
    """Wait for the configured race time limit then finish with FinishReason.TIMEOUT."""
    try:
        limit = rooms_mod.RACE_TIME_LIMIT_SECONDS
        wall_deadline = time.time() + limit
        while True:
            remaining = wall_deadline - time.time()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)
        game_over = await room_manager.timeout_race(
            room_code,
            force_now=started_at + limit,
        )
        if game_over is not None:
            await hub.broadcast(room_code, game_over)
    except asyncio.CancelledError:
        return


async def _run_countdown_and_start(
    room_code: str,
    start_at: float,
    room_manager: RoomManager,
    wiki: WikiClient,
    hub: ConnectionHub,
    app_state: Any = None,
) -> None:
    """Wait until start_at then transition the room to RUNNING and notify players."""
    try:
        delay = max(0.0, start_at - time.time())
        await asyncio.sleep(delay)
        result = await room_manager.start_race(room_code, wiki)
        if result is None:
            return
        room, start_article = result
        players_payload = room_manager.public_players(room)
        article_payload = ArticlePayload(
            title=start_article.canonical_title,
            html=start_article.html,
            stylesheets=_resolve_stylesheets(app_state, start_article.stylesheets),
        )
        end_title = room.end.title if room.end else ""
        end_summary = room_manager.article_summary(room.end)
        started_at = room.started_at or time.time()
        room.timeout_task = asyncio.create_task(
            _run_race_timeout(room.code, started_at, room_manager, hub)
        )

        send_tasks = []
        for player in room_manager.connected_players(room):
            msg = GameStartedMessage(
                started_at=started_at,
                start_title=start_article.canonical_title,
                end_title=end_title,
                end_summary=end_summary,
                disqualify_on_tab_switch=room.disqualify_on_tab_switch,
                time_limit_seconds=rooms_mod.RACE_TIME_LIMIT_SECONDS,
                article=article_payload,
                your_path=[
                    PathStepPayload(
                        title=s.title,
                        elapsed_ms=s.elapsed_ms,
                        timestamp=s.timestamp,
                    )
                    for s in player.path
                ],
                players=players_payload,
            )
            send_tasks.append(hub.send_to_player(room.code, player.username, msg))
        if send_tasks:
            await asyncio.gather(*send_tasks, return_exceptions=True)
    except asyncio.CancelledError:
        return


async def _handle_client_message(
    raw_text: str,
    received_at: float,
    room_code: str,
    username: str,
    websocket: WebSocket,
    room_manager: RoomManager,
    wiki: WikiClient,
    hub: ConnectionHub,
) -> bool:
    """Parse, validate, and dispatch one incoming WebSocket message.

    Returns True if the connection should close (leave_room).
    """
    try:
        data: Any = json.loads(raw_text)
        msg = CLIENT_MESSAGE_ADAPTER.validate_python(data)
    except (json.JSONDecodeError, ValidationError):
        await hub.send_model(
            websocket,
            ErrorMessage(
                code=ErrorCode.INVALID_MESSAGE,
                message="Invalid message format.",
            ),
        )
        return False

    try:
        if isinstance(msg, (PongMessage, AuthMessage)):
            return False

        if isinstance(msg, LeaveRoomMessage):
            hub.unregister_if_current(room_code, username, websocket)
            updated_room, _host_changed, game_abandoned = await room_manager.leave_room(
                room_code, username
            )
            if updated_room is not None and not game_abandoned:
                await hub.broadcast(
                    updated_room.code,
                    PlayerEventMessage(
                        type="player_left",
                        username=username,
                        host=updated_room.host,
                        players=room_manager.public_players(updated_room),
                        permanent=True,
                        reason="quit",
                    ),
                )
            with contextlib.suppress(Exception):
                if websocket.application_state == WebSocketState.CONNECTED:
                    await websocket.close(code=1000, reason="left_room")
            return True

        if isinstance(msg, PrefetchMessage):
            target = await room_manager.authorize_prefetch(
                code=room_code,
                username=username,
                raw_title=msg.title,
                wiki=wiki,
            )
            if target is not None:
                _spawn_bg_task(
                    websocket.app.state,
                    _run_player_prefetch(room_code, username, target, room_manager, wiki),
                )
            return False

        if isinstance(msg, SetTabRuleMessage):
            room = await room_manager.set_tab_rule(
                code=room_code,
                username=username,
                enabled=msg.enabled,
            )
            await hub.broadcast(
                room.code,
                ConfigUpdatedMessage(
                    start=room_manager.article_summary(room.start),
                    end=room_manager.article_summary(room.end),
                    disqualify_on_tab_switch=room.disqualify_on_tab_switch,
                ),
            )
            return False

        if isinstance(msg, SetAvatarMessage):
            room = await room_manager.set_avatar(
                code=room_code,
                username=username,
                avatar=msg.avatar,
            )
            await hub.broadcast(
                room.code,
                AvatarUpdatedMessage(
                    username=username,
                    avatar=msg.avatar,
                    players=room_manager.public_players(room),
                ),
            )
            return False

        if isinstance(msg, (TabSwitchedMessage, TabHiddenMessage)):
            updated_room, hidden_at = await room_manager.mark_tab_hidden(room_code, username)
            if updated_room is not None and hidden_at is not None:
                target_player = updated_room.players.get(username)
                if target_player is not None and (
                    target_player.tab_dq_task is None or target_player.tab_dq_task.done()
                ):
                    target_player.tab_dq_task = asyncio.create_task(
                        _run_tab_grace_disqualification(
                            room_code=updated_room.code,
                            username=username,
                            hidden_at=hidden_at,
                            room_manager=room_manager,
                            hub=hub,
                        )
                    )
            return False

        if isinstance(msg, TabVisibleMessage):
            updated_room, should_dq, hidden_at = await room_manager.mark_tab_visible(
                room_code, username
            )
            if updated_room is not None and should_dq and hidden_at is not None:
                dq_room, disqualified_now, game_abandoned = await room_manager.disqualify_player(
                    room_code,
                    username,
                    expected_hidden_at=hidden_at,
                    force_now=hidden_at + rooms_mod.TAB_SWITCH_GRACE_SECONDS,
                )
                if dq_room is not None and disqualified_now:
                    await hub.broadcast(
                        dq_room.code,
                        PlayerDisqualifiedMessage(
                            username=username,
                            players=room_manager.public_players(dq_room),
                        ),
                    )
                    if game_abandoned:
                        await hub.broadcast(
                            dq_room.code,
                            room_manager.build_game_over_message(dq_room),
                        )
            return False

        if isinstance(msg, UpdateConfigMessage):
            room = await room_manager.update_config(
                code=room_code,
                username=username,
                slot=msg.slot,
                mode=msg.mode,
                title=msg.title,
                wiki=wiki,
            )
            if msg.slot == ArticleSlot.START and room.start is not None:
                _spawn_bg_task(
                    websocket.app.state,
                    _prefetch_lobby_start(wiki, room.start.title),
                )
            await hub.broadcast(
                room.code,
                ConfigUpdatedMessage(
                    start=room_manager.article_summary(room.start),
                    end=room_manager.article_summary(room.end),
                    disqualify_on_tab_switch=room.disqualify_on_tab_switch,
                ),
            )
            return False

        if isinstance(msg, RerollArticleMessage):
            room = await room_manager.reroll_article(
                code=room_code,
                username=username,
                slot=msg.slot,
                wiki=wiki,
            )
            if msg.slot == ArticleSlot.START and room.start is not None:
                _spawn_bg_task(
                    websocket.app.state,
                    _prefetch_lobby_start(wiki, room.start.title),
                )
            await hub.broadcast(
                room.code,
                ConfigUpdatedMessage(
                    start=room_manager.article_summary(room.start),
                    end=room_manager.article_summary(room.end),
                    disqualify_on_tab_switch=room.disqualify_on_tab_switch,
                ),
            )
            return False

        if isinstance(msg, StartGameMessage):
            room, start_at, server_now = await room_manager.prepare_countdown(
                code=room_code,
                username=username,
                wiki=wiki,
            )
            await hub.broadcast(
                room.code,
                CountdownStartedMessage(start_at=start_at, server_now=server_now),
            )
            room.countdown_task = asyncio.create_task(
                _run_countdown_and_start(
                    room_code=room.code,
                    start_at=start_at,
                    room_manager=room_manager,
                    wiki=wiki,
                    hub=hub,
                    app_state=websocket.app.state,
                )
            )
            return False

        if isinstance(msg, (MoveMessage, BackMessage)):
            t_move_start = time.perf_counter()
            if isinstance(msg, MoveMessage):
                outcome = await room_manager.process_move(
                    code=room_code,
                    username=username,
                    clicked_title=msg.title,
                    wiki=wiki,
                    received_at=received_at,
                )
            else:
                outcome = await room_manager.process_back(
                    code=room_code,
                    username=username,
                    wiki=wiki,
                    received_at=received_at,
                )
            await _send_move_outcome(
                websocket=websocket,
                hub=hub,
                room_manager=room_manager,
                outcome=outcome,
                username=username,
                t_move_start=t_move_start,
            )
            return False

        if isinstance(msg, PlayAgainMessage):
            room = await room_manager.play_again(code=room_code, username=username)
            for player in room_manager.connected_players(room):
                state_msg = room_manager.build_room_state_message(
                    room, player.username, current_article=None
                )
                await hub.send_to_player(room.code, player.username, state_msg)
            return False
    except RoomError as exc:
        await hub.send_model(
            websocket,
            ErrorMessage(code=exc.code, message=exc.message),
        )
    return False


async def _run_tab_grace_disqualification(
    room_code: str,
    username: str,
    hidden_at: float,
    room_manager: RoomManager,
    hub: ConnectionHub,
) -> None:
    """Wait TAB_SWITCH_GRACE_SECONDS while hidden, then disqualify unless player returned."""
    try:
        grace = rooms_mod.TAB_SWITCH_GRACE_SECONDS
        wall_deadline = time.time() + grace
        while True:
            remaining = wall_deadline - time.time()
            if remaining <= 0:
                break
            await asyncio.sleep(remaining)

        updated_room, disqualified_now, game_abandoned = await room_manager.disqualify_player(
            room_code,
            username,
            expected_hidden_at=hidden_at,
            force_now=hidden_at + grace,
        )
        if updated_room is not None and disqualified_now:
            await hub.broadcast(
                updated_room.code,
                PlayerDisqualifiedMessage(
                    username=username,
                    players=room_manager.public_players(updated_room),
                ),
            )
            if game_abandoned:
                await hub.broadcast(
                    updated_room.code,
                    room_manager.build_game_over_message(updated_room),
                )
    except asyncio.CancelledError:
        return


async def _send_move_outcome(
    websocket: WebSocket,
    hub: ConnectionHub,
    room_manager: RoomManager,
    outcome: MoveOutcome,
    username: str,
    t_move_start: float,
) -> None:
    """Serialize and send move_accepted, record MoveTiming, and broadcast progress."""
    accepted_msg = MoveAcceptedMessage(
        step=PathStepPayload(
            title=outcome.step.title,
            elapsed_ms=outcome.step.elapsed_ms,
            timestamp=outcome.step.timestamp,
        ),
        clicks=outcome.player.clicks,
        can_go_back=len(outcome.player.nav_stack) > 1,
        article=ArticlePayload(
            title=outcome.article.canonical_title,
            html=outcome.article.html,
            stylesheets=_resolve_stylesheets(
                websocket.app.state, outcome.article.stylesheets
            ),
        ),
    )
    t_ser_start = time.perf_counter()
    serialized_payload = accepted_msg.model_dump_json()
    json_serialize_ms = (time.perf_counter() - t_ser_start) * 1000.0

    t_send_start = time.perf_counter()
    if (
        websocket.client_state == WebSocketState.CONNECTED
        and websocket.application_state == WebSocketState.CONNECTED
    ):
        with contextlib.suppress(Exception):
            await websocket.send_text(serialized_payload)
    ws_send_ms = (time.perf_counter() - t_send_start) * 1000.0
    total_ms = (time.perf_counter() - t_move_start) * 1000.0

    at = outcome.article_timing
    move_timing = MoveTiming(
        wiki_fetch_ms=at.wiki_fetch_ms if at else 0.0,
        parse_sanitize_ms=at.parse_sanitize_ms if at else 0.0,
        link_extract_ms=at.link_extract_ms if at else 0.0,
        toc_extract_ms=at.toc_extract_ms if at else 0.0,
        json_serialize_ms=json_serialize_ms,
        ws_send_ms=ws_send_ms,
        total_ms=total_ms,
        cache_hit=at.cache_hit if at else False,
    )
    LOGGER.info(move_timing.format_log(outcome.room.code, username, outcome.step.title))
    if hasattr(websocket.app.state, "last_move_timings"):
        websocket.app.state.last_move_timings.append(move_timing)

    players_payload = room_manager.public_players(outcome.room)
    await hub.broadcast(
        outcome.room.code,
        PlayerProgressMessage(
            username=username,
            clicks=outcome.player.clicks,
            players=players_payload,
        ),
    )
    if outcome.won:
        await hub.broadcast(
            outcome.room.code,
            room_manager.build_game_over_message(outcome.room),
        )


async def _await_reconnect_token(
    websocket: WebSocket,
    hub: ConnectionHub,
) -> str | None:
    """Wait for the client's first WebSocket message containing an auth token."""
    try:
        raw_auth = await asyncio.wait_for(
            websocket.receive_text(),
            timeout=RECONNECT_AUTH_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        await hub.send_model(
            websocket,
            ErrorMessage(
                code=ErrorCode.AUTH_REQUIRED,
                message="Reconnect authentication timed out.",
            ),
        )
        await websocket.close(code=4001, reason=ErrorCode.AUTH_REQUIRED.value)
        return None
    except WebSocketDisconnect:
        return None

    try:
        parsed = CLIENT_MESSAGE_ADAPTER.validate_python(json.loads(raw_auth))
    except (json.JSONDecodeError, ValidationError):
        await hub.send_model(
            websocket,
            ErrorMessage(
                code=ErrorCode.AUTH_REQUIRED,
                message="First message must authenticate with your reconnect token.",
            ),
        )
        await websocket.close(code=4001, reason=ErrorCode.AUTH_REQUIRED.value)
        return None

    if not isinstance(parsed, AuthMessage):
        await hub.send_model(
            websocket,
            ErrorMessage(
                code=ErrorCode.AUTH_REQUIRED,
                message="First message must authenticate with your reconnect token.",
            ),
        )
        await websocket.close(code=4001, reason=ErrorCode.AUTH_REQUIRED.value)
        return None

    return parsed.token


@router.websocket("/ws/{room_code}")
async def websocket_endpoint(
    websocket: WebSocket,
    room_code: str,
    username: str = Query(default=""),
) -> None:
    """Authoritative WebSocket endpoint for a WikiRace room."""
    room_manager: RoomManager = websocket.app.state.room_manager
    wiki: WikiClient = websocket.app.state.wiki_client
    hub: ConnectionHub = websocket.app.state.connection_hub

    await websocket.accept()

    normalized_code = room_code.strip().upper()
    try:
        auth_required = await room_manager.check_join_auth_required(
            code=normalized_code,
            raw_username=username,
            is_existing_socket_live=hub.is_socket_live,
        )
    except RoomError as exc:
        await hub.send_model(
            websocket,
            ErrorMessage(code=exc.code, message=exc.message),
        )
        await websocket.close(code=4000, reason=exc.code.value)
        return

    reconnect_token: str | None = None
    if auth_required:
        reconnect_token = await _await_reconnect_token(websocket, hub)
        if reconnect_token is None:
            return

    try:
        room, player, reconnected = await room_manager.join_or_reconnect(
            code=normalized_code,
            raw_username=username,
            reconnect_token=reconnect_token,
            is_existing_socket_live=hub.is_socket_live,
        )
    except RoomError as exc:
        await hub.send_model(
            websocket,
            ErrorMessage(code=exc.code, message=exc.message),
        )
        close_code = 4001 if exc.code == ErrorCode.INVALID_TOKEN else 4000
        await websocket.close(code=close_code, reason=exc.code.value)
        return

    hub.register(room.code, player.username, websocket)

    current_article: CachedArticle | None = None
    if room.state == RoomState.RUNNING and (player.nav_stack or player.path):
        active_title = player.nav_stack[-1] if player.nav_stack else player.path[-1].title
        try:
            current_article = await wiki.get_article(active_title)
        except WikiError as exc:
            await hub.send_model(
                websocket,
                ErrorMessage(code=ErrorCode.WIKI_ERROR, message=str(exc)),
            )

    state_msg = room_manager.build_room_state_message(
        room,
        player.username,
        current_article=current_article,
        include_reconnect_token=not reconnected,
    )
    if state_msg.current_article is not None and current_article is not None:
        state_msg.current_article.stylesheets = _resolve_stylesheets(
            websocket.app.state, current_article.stylesheets
        )
    await hub.send_model(websocket, state_msg)

    event_type = "player_reconnected" if reconnected else "player_joined"
    await hub.broadcast(
        room.code,
        PlayerEventMessage(
            type=event_type,
            username=player.username,
            host=room.host,
            players=room_manager.public_players(room),
            permanent=False,
        ),
        exclude=player.username,
    )

    heartbeat_task = asyncio.create_task(_heartbeat_loop(websocket))
    try:
        while True:
            raw_text = await websocket.receive_text()
            received_at = room_manager._now()
            should_close = await _handle_client_message(
                raw_text=raw_text,
                received_at=received_at,
                room_code=room.code,
                username=player.username,
                websocket=websocket,
                room_manager=room_manager,
                wiki=wiki,
                hub=hub,
            )
            if should_close:
                break
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        heartbeat_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat_task

        removed = hub.unregister_if_current(room.code, player.username, websocket)
        if removed:
            updated_room, _host_changed, game_abandoned = await room_manager.disconnect_player(
                room.code, player.username
            )
            if updated_room is not None and not game_abandoned:
                await hub.broadcast(
                    updated_room.code,
                    PlayerEventMessage(
                        type="player_left",
                        username=player.username,
                        host=updated_room.host,
                        players=room_manager.public_players(updated_room),
                        permanent=False,
                    ),
                )
