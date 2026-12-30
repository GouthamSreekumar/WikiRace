"""In-memory room management, move validation, and lifecycle cleanup for WikiRace."""

from __future__ import annotations

import asyncio
import hmac
import os
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.metrics import ArticleTiming

from app.models import (
    ArticleConfig,
    ArticleMode,
    ArticlePayload,
    ArticleSlot,
    ArticleSummary,
    AvatarConfig,
    ErrorCode,
    FinishReason,
    GameOverMessage,
    GameOverPayload,
    PathStep,
    PathStepPayload,
    Player,
    PlayerPublicPayload,
    PlayerResultPayload,
    Room,
    RoomState,
    RoomStateMessage,
)
from app.wiki import (
    CachedArticle,
    WikiClient,
    WikiError,
    WikiInvalidNamespaceError,
    has_disallowed_namespace,
    normalize_title,
)

MAX_PLAYERS_PER_ROOM = 8
RECONNECT_GRACE_SECONDS = 60.0
EMPTY_ROOM_TTL_SECONDS = 600.0
FINISHED_ROOM_TTL_SECONDS = 1800.0
COUNTDOWN_SECONDS = 3.0
RACE_TIME_LIMIT_SECONDS = float(os.environ.get("RACE_TIME_LIMIT_SECONDS", "600"))
TAB_SWITCH_GRACE_SECONDS = float(os.environ.get("TAB_SWITCH_GRACE_SECONDS", "3.0"))
AVATAR_RATE_LIMIT_MAX = 10
AVATAR_RATE_LIMIT_WINDOW_SECONDS = 10.0
ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
ROOM_CODE_LENGTH = 6
MAX_USERNAME_LENGTH = 24


class RoomError(Exception):
    """Domain error carrying a pinned ErrorCode and user-friendly message."""

    def __init__(self, code: ErrorCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(slots=True)
class MoveOutcome:
    """Result of processing a validated move."""

    room: Room
    player: Player
    step: PathStep
    article: CachedArticle
    won: bool
    article_timing: ArticleTiming | None = None


@dataclass(slots=True)
class EvictedPlayerNotice:
    """Notification emitted when a disconnected player's grace window expires."""

    room_code: str
    username: str
    host: str
    players: list[PlayerPublicPayload]


def validate_username(raw: str) -> str:
    """Validate and trim a player's username."""
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > MAX_USERNAME_LENGTH:
        raise RoomError(
            ErrorCode.INVALID_USERNAME,
            f"Username must be between 1 and {MAX_USERNAME_LENGTH} characters.",
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise RoomError(
            ErrorCode.INVALID_USERNAME,
            "Username contains invalid control characters.",
        )
    return cleaned


class RoomManager:
    """Single source of truth for all in-memory WikiRace rooms."""

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self.rooms: dict[str, Room] = {}
        self._now: Callable[[], float] = clock or time.time

    def _generate_code(self) -> str:
        """Generate a unique 6-character uppercase room code."""
        for _ in range(100):
            code = "".join(secrets.choice(ROOM_CODE_ALPHABET) for _ in range(ROOM_CODE_LENGTH))
            if code not in self.rooms:
                return code
        raise RuntimeError("Failed to allocate unique room code.")

    def create_room(self) -> Room:
        """Create a new empty room in LOBBY state."""
        code = self._generate_code()
        now = self._now()
        room = Room(code=code, host="", created_at=now, empty_since=now)
        self.rooms[code] = room
        return room

    def get_room(self, code: str) -> Room | None:
        """Return a room by normalized code, or None if missing."""
        return self.rooms.get(code.strip().upper())

    @staticmethod
    def _cancel_task(task: asyncio.Task[None] | None) -> None:
        """Cancel a room background task unless it is the currently executing task."""
        if task is not None and not task.done():
            if task is not asyncio.current_task():
                task.cancel()

    @classmethod
    def _cancel_room_tasks(cls, room: Room) -> None:
        """Cancel countdown, race-timeout, and per-player tab grace tasks for a room."""
        cls._cancel_task(room.countdown_task)
        cls._cancel_task(room.timeout_task)
        room.countdown_task = None
        room.timeout_task = None
        for p in room.players.values():
            cls._cancel_task(p.tab_dq_task)
            p.tab_dq_task = None
            p.tab_hidden_at = None

    def cancel_all_tasks(self) -> None:
        """Cancel all countdown, timeout, and tab-grace tasks across all rooms on shutdown."""
        for room in list(self.rooms.values()):
            self._cancel_room_tasks(room)

    @staticmethod
    def active_players(room: Room) -> list[Player]:
        """Return players who have not quit or been permanently evicted."""
        return [
            p
            for p in room.players.values()
            if not p.permanently_removed and not p.quit
        ]

    @staticmethod
    def connected_players(room: Room) -> list[Player]:
        """Return currently connected players."""
        return [
            p
            for p in room.players.values()
            if p.connected and not p.permanently_removed and not p.quit
        ]

    @staticmethod
    def public_players(room: Room) -> list[PlayerPublicPayload]:
        """Serialize active and mid-round quit players without revealing routes."""
        return [
            PlayerPublicPayload(
                username=p.username,
                clicks=p.clicks,
                finished=p.finished,
                connected=p.connected,
                quit=p.quit,
                disqualified=p.disqualified,
                avatar=p.avatar,
            )
            for p in room.players.values()
            if not p.permanently_removed
        ]

    @staticmethod
    def build_results(room: Room) -> list[PlayerResultPayload]:
        """Build full results including unfinished, quit, and evicted racers."""
        items: list[PlayerResultPayload] = []
        for player in room.players.values():
            if player.permanently_removed and not player.path and not player.quit:
                continue
            steps = [
                PathStepPayload(
                    title=step.title,
                    elapsed_ms=step.elapsed_ms,
                    timestamp=step.timestamp,
                )
                for step in player.path
            ]
            items.append(
                PlayerResultPayload(
                    username=player.username,
                    clicks=player.clicks,
                    finished=player.finished,
                    quit=player.quit,
                    disqualified=player.disqualified,
                    avatar=player.avatar,
                    elapsed_ms=steps[-1].elapsed_ms if player.finished and steps else None,
                    path=steps,
                )
            )
        items.sort(
            key=lambda r: (
                not r.finished,
                r.disqualified,
                r.quit,
                -len(r.path),
                r.clicks,
                r.username.lower(),
            )
        )
        return items

    @classmethod
    def build_game_over_payload(cls, room: Room) -> GameOverPayload:
        """Build GameOverPayload for room_state when FINISHED."""
        reason = room.finish_reason or FinishReason.ABANDONED
        winner_elapsed: int | None = None
        if reason == FinishReason.WINNER and room.winner and room.winner in room.players:
            winner_path = room.players[room.winner].path
            if winner_path:
                winner_elapsed = winner_path[-1].elapsed_ms
        return GameOverPayload(
            reason=reason,
            winner=room.winner,
            elapsed_ms=winner_elapsed,
            end_title=room.end.title if room.end else None,
            results=cls.build_results(room),
        )

    @classmethod
    def build_game_over_message(cls, room: Room) -> GameOverMessage:
        """Build GameOverMessage for broadcast when a race ends."""
        payload = cls.build_game_over_payload(room)
        return GameOverMessage(
            reason=payload.reason,
            winner=payload.winner,
            elapsed_ms=payload.elapsed_ms,
            end_title=payload.end_title,
            results=payload.results,
        )

    @staticmethod
    def article_summary(cfg: ArticleConfig | None) -> ArticleSummary | None:
        """Serialize an ArticleConfig including optional summary metadata."""
        if cfg is None:
            return None
        return ArticleSummary(
            title=cfg.title,
            mode=cfg.mode,
            description=cfg.description,
            extract=cfg.extract,
            thumbnail_url=cfg.thumbnail_url,
        )

    def build_room_state_message(
        self,
        room: Room,
        username: str,
        current_article: CachedArticle | None = None,
        include_reconnect_token: bool = False,
    ) -> RoomStateMessage:
        """Build a full room_state snapshot tailored to a player.

        Enforces current_article=None and your_path=[] in LOBBY and COUNTDOWN.
        """
        player = room.players[username]
        if room.state in (RoomState.LOBBY, RoomState.COUNTDOWN):
            your_path: list[PathStepPayload] = []
            article_payload: ArticlePayload | None = None
        else:
            your_path = [
                PathStepPayload(
                    title=step.title,
                    elapsed_ms=step.elapsed_ms,
                    timestamp=step.timestamp,
                )
                for step in player.path
            ]
            article_payload = (
                ArticlePayload(
                    title=current_article.canonical_title,
                    html=current_article.html,
                    stylesheets=list(current_article.stylesheets),
                )
                if current_article is not None and room.state == RoomState.RUNNING
                else None
            )

        results = (
            self.build_game_over_payload(room)
            if room.state == RoomState.FINISHED
            else None
        )

        return RoomStateMessage(
            code=room.code,
            state=room.state,
            host=room.host,
            you=username,
            reconnect_token=player.reconnect_token if include_reconnect_token else None,
            start=self.article_summary(room.start),
            end=self.article_summary(room.end),
            disqualify_on_tab_switch=room.disqualify_on_tab_switch,
            started_at=room.started_at,
            countdown_start_at=room.countdown_start_at
            if room.state == RoomState.COUNTDOWN
            else None,
            server_now=self._now(),
            time_limit_seconds=RACE_TIME_LIMIT_SECONDS,
            players=self.public_players(room),
            your_path=your_path,
            can_go_back=(room.state == RoomState.RUNNING and len(player.nav_stack) > 1),
            current_article=article_payload,
            results=results,
        )

    async def check_join_auth_required(
        self,
        code: str,
        raw_username: str,
        is_existing_socket_live: Callable[[str, str], bool] | None = None,
    ) -> bool:
        """Check whether connecting as raw_username requires reconnect token auth."""
        username = validate_username(raw_username)
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code.upper()}' was not found.")

        async with room.lock:
            existing = room.players.get(username)
            if existing is not None and existing.quit:
                raise RoomError(
                    ErrorCode.GAME_IN_PROGRESS,
                    "You quit this match and cannot rejoin until the room returns to the lobby.",
                )
            if existing is not None and not existing.permanently_removed:
                socket_live = (
                    is_existing_socket_live(room.code, username)
                    if is_existing_socket_live is not None
                    else existing.connected
                )
                if existing.connected and socket_live:
                    raise RoomError(
                        ErrorCode.DUPLICATE_USERNAME,
                        f"Username '{username}' is already in use in this room.",
                    )
                return True

            if room.state in (RoomState.COUNTDOWN, RoomState.RUNNING):
                raise RoomError(
                    ErrorCode.GAME_IN_PROGRESS,
                    "Cannot join with a new username while a race is in progress.",
                )
            if len(self.active_players(room)) >= MAX_PLAYERS_PER_ROOM:
                raise RoomError(
                    ErrorCode.ROOM_FULL,
                    f"Room '{room.code}' is full (max {MAX_PLAYERS_PER_ROOM} players).",
                )
            return False

    async def join_or_reconnect(
        self,
        code: str,
        raw_username: str,
        reconnect_token: str | None = None,
        is_existing_socket_live: Callable[[str, str], bool] | None = None,
    ) -> tuple[Room, Player, bool]:
        """Join a room or reconnect an existing disconnected/dead-socket player."""
        username = validate_username(raw_username)
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code.upper()}' was not found.")

        async with room.lock:
            existing = room.players.get(username)
            if existing is not None and existing.quit:
                raise RoomError(
                    ErrorCode.GAME_IN_PROGRESS,
                    "You quit this match and cannot rejoin until the room returns to the lobby.",
                )
            if existing is not None and not existing.permanently_removed:
                socket_live = (
                    is_existing_socket_live(room.code, username)
                    if is_existing_socket_live is not None
                    else existing.connected
                )
                if existing.connected and socket_live:
                    raise RoomError(
                        ErrorCode.DUPLICATE_USERNAME,
                        f"Username '{username}' is already in use in this room.",
                    )
                if (
                    not reconnect_token
                    or not existing.reconnect_token
                    or not hmac.compare_digest(reconnect_token, existing.reconnect_token)
                ):
                    raise RoomError(
                        ErrorCode.INVALID_TOKEN,
                        "Valid reconnect token is required to reclaim this username.",
                    )
                existing.connected = True
                existing.disconnected_at = None
                room.empty_since = None
                if not room.host or room.host not in room.players or not room.players[room.host].connected:
                    room.host = username
                return room, existing, True

            if room.state in (RoomState.COUNTDOWN, RoomState.RUNNING):
                raise RoomError(
                    ErrorCode.GAME_IN_PROGRESS,
                    "Cannot join with a new username while a race is in progress.",
                )

            if len(self.active_players(room)) >= MAX_PLAYERS_PER_ROOM:
                raise RoomError(
                    ErrorCode.ROOM_FULL,
                    f"Room '{room.code}' is full (max {MAX_PLAYERS_PER_ROOM} players).",
                )

            player = Player(
                username=username,
                connected=True,
                reconnect_token=secrets.token_urlsafe(32),
            )
            room.players[username] = player
            room.empty_since = None
            if (
                not room.host
                or room.host not in room.players
                or room.players[room.host].permanently_removed
                or not room.players[room.host].connected
            ):
                room.host = username
            return room, player, False

    async def disconnect_player(self, code: str, username: str) -> tuple[Room | None, bool, bool]:
        """Mark a player disconnected, reassign host if needed, and handle abandonment.

        Returns (room, host_changed, game_abandoned).
        """
        room = self.get_room(code)
        if room is None:
            return None, False, False

        async with room.lock:
            player = room.players.get(username)
            if player is None or player.permanently_removed or player.quit:
                return room, False, False

            now = self._now()
            player.connected = False
            player.disconnected_at = now

            host_changed = False
            connected = self.connected_players(room)
            if room.host == username and connected:
                room.host = connected[0].username
                host_changed = True

            game_abandoned = False
            if not connected:
                room.empty_since = now
                if room.state in (RoomState.COUNTDOWN, RoomState.RUNNING):
                    self._cancel_room_tasks(room)
                    room.countdown_start_at = None
                    room.state = RoomState.FINISHED
                    room.finish_reason = FinishReason.ABANDONED
                    room.winner = None
                    room.finished_at = now
                    game_abandoned = True

            return room, host_changed, game_abandoned

    async def leave_room(self, code: str, username: str) -> tuple[Room | None, bool, bool]:
        """Permanently remove or mark a player as quit, reassign host, and handle abandonment.

        Returns (room, host_changed, game_abandoned).
        """
        room = self.get_room(code)
        if room is None:
            return None, False, False

        async with room.lock:
            player = room.players.get(username)
            if player is None or player.permanently_removed or player.quit:
                return room, False, False

            now = self._now()
            self._cancel_task(player.tab_dq_task)
            player.tab_dq_task = None
            player.tab_hidden_at = None
            if room.state in (RoomState.LOBBY, RoomState.FINISHED):
                del room.players[username]
            else:
                player.quit = True
                player.finished = False
                player.connected = False
                player.disconnected_at = now

            host_changed = False
            connected = self.connected_players(room)
            if room.host == username:
                if connected:
                    room.host = connected[0].username
                else:
                    room.host = ""
                host_changed = True

            game_abandoned = False
            if not connected:
                room.empty_since = now
                if room.state in (RoomState.COUNTDOWN, RoomState.RUNNING):
                    self._cancel_room_tasks(room)
                    room.countdown_start_at = None
                    room.state = RoomState.FINISHED
                    room.finish_reason = FinishReason.ABANDONED
                    room.winner = None
                    room.finished_at = now
                    game_abandoned = True

            return room, host_changed, game_abandoned

    async def update_config(
        self,
        code: str,
        username: str,
        slot: ArticleSlot,
        mode: ArticleMode,
        title: str | None,
        wiki: WikiClient,
    ) -> Room:
        """Validate and update start/end article configuration for a lobby."""
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")

        async with room.lock:
            if room.host != username:
                raise RoomError(ErrorCode.NOT_HOST, "Only the host can configure articles.")
            if room.state != RoomState.LOBBY:
                raise RoomError(ErrorCode.WRONG_STATE, "Articles can only be changed in the lobby.")

        is_end = slot == ArticleSlot.END
        try:
            if mode == ArticleMode.MANUAL:
                if not title or not title.strip():
                    raise RoomError(ErrorCode.INVALID_CONFIG, "Please select a Wikipedia article.")
                resolved_title = await wiki.validate_manual_article(title, is_end=is_end)
            else:
                resolved_title = await wiki.get_random_article(is_end=is_end)
        except WikiInvalidNamespaceError as exc:
            raise RoomError(ErrorCode.INVALID_NAMESPACE, str(exc)) from exc
        except WikiError as exc:
            raise RoomError(ErrorCode.WIKI_ERROR, str(exc)) from exc

        summary = None
        if is_end:
            summary = await wiki.get_article_summary(resolved_title, priority=True)

        async with room.lock:
            if room.host != username:
                raise RoomError(ErrorCode.NOT_HOST, "Host changed before configuration applied.")
            if room.state != RoomState.LOBBY:
                raise RoomError(ErrorCode.WRONG_STATE, "Room left the lobby while configuring.")
            config = ArticleConfig(
                title=resolved_title,
                mode=mode,
                description=summary.description if summary else None,
                extract=summary.extract if summary else None,
                thumbnail_url=summary.thumbnail_url if summary else None,
            )
            if slot == ArticleSlot.START:
                room.start = config
            else:
                room.end = config
            return room

    async def reroll_article(
        self,
        code: str,
        username: str,
        slot: ArticleSlot,
        wiki: WikiClient,
    ) -> Room:
        """Roll a new validated random article for start or end."""
        return await self.update_config(
            code=code,
            username=username,
            slot=slot,
            mode=ArticleMode.RANDOM,
            title=None,
            wiki=wiki,
        )

    async def prepare_countdown(
        self,
        code: str,
        username: str,
        wiki: WikiClient,
    ) -> tuple[Room, float, float]:
        """Prefetch start article, validate target, and enter COUNTDOWN state."""
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")

        async with room.lock:
            if room.host != username:
                raise RoomError(ErrorCode.NOT_HOST, "Only the host can start the race.")
            if room.state != RoomState.LOBBY:
                raise RoomError(ErrorCode.WRONG_STATE, "Race can only start from the lobby.")
            if room.start is None or room.end is None:
                raise RoomError(
                    ErrorCode.INVALID_CONFIG,
                    "Pick both a start and end article before starting.",
                )
            start_title = room.start.title
            end_title = room.end.title
            if normalize_title(start_title) == normalize_title(end_title):
                raise RoomError(
                    ErrorCode.INVALID_CONFIG,
                    "Start and end articles must be different.",
                )

        # Prefetch start article and resolve end title before broadcasting countdown.
        try:
            start_article = await wiki.get_article(start_title)
            end_canonical = await wiki.resolve_title(end_title)
        except WikiInvalidNamespaceError as exc:
            raise RoomError(ErrorCode.INVALID_NAMESPACE, str(exc)) from exc
        except WikiError as exc:
            raise RoomError(ErrorCode.WIKI_ERROR, str(exc)) from exc

        async with room.lock:
            if room.host != username:
                raise RoomError(ErrorCode.NOT_HOST, "Only the host can start the race.")
            if room.state != RoomState.LOBBY:
                raise RoomError(ErrorCode.WRONG_STATE, "Room is no longer in the lobby.")
            if room.start is None or room.end is None:
                raise RoomError(ErrorCode.INVALID_CONFIG, "Start or end article is missing.")
            if start_article.canonical_title == end_canonical:
                raise RoomError(
                    ErrorCode.INVALID_CONFIG,
                    "Start and end articles resolve to the same Wikipedia page.",
                )
            room.start = ArticleConfig(title=start_article.canonical_title, mode=room.start.mode)
            room.end = ArticleConfig(
                title=end_canonical,
                mode=room.end.mode,
                description=room.end.description,
                extract=room.end.extract,
                thumbnail_url=room.end.thumbnail_url,
            )
            now = self._now()
            start_at = now + COUNTDOWN_SECONDS
            room.state = RoomState.COUNTDOWN
            room.countdown_start_at = start_at
            return room, start_at, now

    async def start_race(
        self,
        code: str,
        wiki: WikiClient,
    ) -> tuple[Room, CachedArticle] | None:
        """Transition a COUNTDOWN room to RUNNING and initialize player paths."""
        room = self.get_room(code)
        if room is None or room.start is None:
            return None

        async with room.lock:
            if room.state != RoomState.COUNTDOWN:
                return None
            start_title = room.start.title

        start_article = await wiki.get_article(start_title)

        async with room.lock:
            if room.state != RoomState.COUNTDOWN or room.start is None:
                return None
            if not self.connected_players(room):
                room.state = RoomState.FINISHED
                room.finish_reason = FinishReason.ABANDONED
                room.winner = None
                room.finished_at = self._now()
                room.countdown_start_at = None
                return None

            now = self._now()
            room.state = RoomState.RUNNING
            room.started_at = now
            room.countdown_start_at = None
            room.finished_at = None
            room.finish_reason = None
            room.winner = None
            for player in self.active_players(room):
                player.path = [
                    PathStep(
                        title=start_article.canonical_title,
                        elapsed_ms=0,
                        timestamp=now,
                    )
                ]
                player.nav_stack = [start_article.canonical_title]
                player.clicks = 0
                player.finished = False
                player.disqualified = False
                self._cancel_task(player.tab_dq_task)
                player.tab_dq_task = None
                player.tab_hidden_at = None
            return room, start_article

    async def set_tab_rule(self, code: str, username: str, enabled: bool) -> Room:
        """Toggle the host's tab-switch disqualification rule in LOBBY."""
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")
        async with room.lock:
            if room.host != username:
                raise RoomError(ErrorCode.NOT_HOST, "Only the host can change room rules.")
            if room.state != RoomState.LOBBY:
                raise RoomError(ErrorCode.WRONG_STATE, "Room rules can only be changed in the lobby.")
            room.disqualify_on_tab_switch = enabled
            return room

    async def set_avatar(self, code: str, username: str, avatar: AvatarConfig) -> Room:
        """Update a player's own avatar in LOBBY, enforcing per-player rate limits."""
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")
        async with room.lock:
            player = room.players.get(username)
            if player is None or player.permanently_removed or player.quit:
                raise RoomError(ErrorCode.WRONG_STATE, "Player is not active in this room.")
            if room.state != RoomState.LOBBY:
                raise RoomError(
                    ErrorCode.WRONG_STATE,
                    "Avatars are locked while a race is starting or in progress.",
                )
            now = self._now()
            cutoff = now - AVATAR_RATE_LIMIT_WINDOW_SECONDS
            while player.avatar_change_timestamps and player.avatar_change_timestamps[0] <= cutoff:
                player.avatar_change_timestamps.popleft()
            if len(player.avatar_change_timestamps) >= AVATAR_RATE_LIMIT_MAX:
                raise RoomError(
                    ErrorCode.RATE_LIMITED,
                    "Too many avatar updates. Please wait a few seconds.",
                )
            player.avatar_change_timestamps.append(now)
            player.avatar = avatar
            return room

    async def mark_tab_hidden(self, code: str, username: str) -> tuple[Room | None, float | None]:
        """Record when a player's tab became hidden; return (room, hidden_at) if timer should start."""
        room = self.get_room(code)
        if room is None:
            return None, None

        async with room.lock:
            if room.state != RoomState.RUNNING or not room.disqualify_on_tab_switch:
                return room, None
            player = room.players.get(username)
            if (
                player is None
                or player.permanently_removed
                or player.quit
                or player.finished
                or player.disqualified
            ):
                return room, None
            if player.tab_hidden_at is not None:
                return room, None
            player.tab_hidden_at = self._now()
            return room, player.tab_hidden_at

    async def mark_tab_visible(
        self, code: str, username: str
    ) -> tuple[Room | None, bool, float | None]:
        """Clear pending tab-switch grace if returned within TAB_SWITCH_GRACE_SECONDS.

        Returns (room, should_disqualify_now, hidden_at).
        """
        room = self.get_room(code)
        if room is None:
            return None, False, None

        async with room.lock:
            player = room.players.get(username)
            if player is None:
                return room, False, None
            if (
                room.state != RoomState.RUNNING
                or not room.disqualify_on_tab_switch
                or player.permanently_removed
                or player.quit
                or player.finished
                or player.disqualified
            ):
                self._cancel_task(player.tab_dq_task)
                player.tab_dq_task = None
                player.tab_hidden_at = None
                return room, False, None

            hidden_at = player.tab_hidden_at
            if hidden_at is None:
                return room, False, None

            if (self._now() - hidden_at) >= TAB_SWITCH_GRACE_SECONDS:
                return room, True, hidden_at

            self._cancel_task(player.tab_dq_task)
            player.tab_dq_task = None
            player.tab_hidden_at = None
            return room, False, None

    async def disqualify_player(
        self,
        code: str,
        username: str,
        expected_hidden_at: float | None = None,
        force_now: float | None = None,
    ) -> tuple[Room | None, bool, bool]:
        """Disqualify a player who switched tabs during RUNNING when the rule is enabled.

        Returns (room, newly_disqualified, game_abandoned).
        """
        room = self.get_room(code)
        if room is None:
            return None, False, False

        async with room.lock:
            if room.state != RoomState.RUNNING or not room.disqualify_on_tab_switch:
                return room, False, False
            player = room.players.get(username)
            if (
                player is None
                or player.permanently_removed
                or player.quit
                or player.finished
                or player.disqualified
            ):
                return room, False, False

            if expected_hidden_at is not None:
                if player.tab_hidden_at != expected_hidden_at:
                    return room, False, False
                now = force_now if force_now is not None else self._now()
                if (now - expected_hidden_at) < TAB_SWITCH_GRACE_SECONDS:
                    return room, False, False

            self._cancel_task(player.tab_dq_task)
            player.tab_dq_task = None
            player.tab_hidden_at = None
            player.disqualified = True
            player.finished = False

            eligible_connected = [
                p for p in self.connected_players(room) if not p.disqualified
            ]
            game_abandoned = False
            if not eligible_connected:
                self._cancel_room_tasks(room)
                room.state = RoomState.FINISHED
                room.finish_reason = FinishReason.ABANDONED
                room.winner = None
                room.finished_at = self._now()
                game_abandoned = True

            return room, True, game_abandoned

    async def process_move(
        self,
        code: str,
        username: str,
        clicked_title: str,
        wiki: WikiClient,
        received_at: float | None = None,
    ) -> MoveOutcome:
        """Validate a player's link click, advance their path, and detect victory."""
        move_ts = received_at if received_at is not None else self._now()
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")

        if has_disallowed_namespace(clicked_title):
            raise RoomError(
                ErrorCode.INVALID_NAMESPACE,
                "Only main-namespace Wikipedia articles are allowed.",
            )

        target_title = normalize_title(clicked_title)
        if not target_title:
            raise RoomError(ErrorCode.INVALID_MOVE, "Empty article title.")

        async with room.lock:
            if room.state != RoomState.RUNNING:
                raise RoomError(
                    ErrorCode.WRONG_STATE,
                    "Moves are only allowed while a race is running.",
                )
            player = room.players.get(username)
            if player is None or player.permanently_removed or player.quit:
                raise RoomError(ErrorCode.WRONG_STATE, "Player is not active in this race.")
            if player.disqualified:
                raise RoomError(
                    ErrorCode.WRONG_STATE,
                    "You were disqualified for switching tabs.",
                )
            if player.finished:
                raise RoomError(ErrorCode.WRONG_STATE, "You have already finished.")
            if not player.nav_stack and not player.path:
                raise RoomError(ErrorCode.WRONG_STATE, "Player has no starting article.")
            if room.started_at is not None and (move_ts - room.started_at) >= RACE_TIME_LIMIT_SECONDS:
                raise RoomError(ErrorCode.WRONG_STATE, "The race time limit has expired.")
            current_title = player.nav_stack[-1] if player.nav_stack else player.path[-1].title

        try:
            current_links = await wiki.get_article_links(current_title)
        except WikiError as exc:
            raise RoomError(ErrorCode.WIKI_ERROR, str(exc)) from exc

        async with room.lock:
            if room.state != RoomState.RUNNING:
                raise RoomError(ErrorCode.WRONG_STATE, "The race has already finished.")
            player = room.players.get(username)
            if (
                player is None
                or player.permanently_removed
                or player.quit
                or player.disqualified
                or player.finished
            ):
                raise RoomError(ErrorCode.WRONG_STATE, "Move is no longer valid.")
            active_title = player.nav_stack[-1] if player.nav_stack else (
                player.path[-1].title if player.path else ""
            )
            if active_title != current_title:
                raise RoomError(ErrorCode.WRONG_STATE, "Your current article changed.")
            if target_title not in current_links:
                raise RoomError(
                    ErrorCode.INVALID_MOVE,
                    f"'{target_title}' is not linked from '{current_title}'.",
                )

        try:
            next_article, article_timing = await wiki.get_article_with_timing(target_title)
        except WikiInvalidNamespaceError as exc:
            raise RoomError(ErrorCode.INVALID_NAMESPACE, str(exc)) from exc
        except WikiError as exc:
            raise RoomError(ErrorCode.WIKI_ERROR, str(exc)) from exc

        async with room.lock:
            if room.state != RoomState.RUNNING:
                raise RoomError(ErrorCode.WRONG_STATE, "The race has already finished.")
            player = room.players.get(username)
            if (
                player is None
                or player.permanently_removed
                or player.quit
                or player.disqualified
                or player.finished
            ):
                raise RoomError(ErrorCode.WRONG_STATE, "Move is no longer valid.")
            active_title = player.nav_stack[-1] if player.nav_stack else (
                player.path[-1].title if player.path else ""
            )
            if active_title != current_title:
                raise RoomError(ErrorCode.WRONG_STATE, "Your current article changed.")
            if room.started_at is not None and (move_ts - room.started_at) >= RACE_TIME_LIMIT_SECONDS:
                raise RoomError(ErrorCode.WRONG_STATE, "The race time limit has expired.")

            started_at = room.started_at if room.started_at is not None else move_ts
            elapsed_ms = max(0, int(round((move_ts - started_at) * 1000)))
            step = PathStep(
                title=next_article.canonical_title,
                elapsed_ms=elapsed_ms,
                timestamp=move_ts,
            )
            player.path.append(step)
            if not player.nav_stack and current_title:
                player.nav_stack.append(current_title)
            player.nav_stack.append(next_article.canonical_title)
            player.clicks += 1

            won = bool(room.end and next_article.canonical_title == room.end.title)
            if won:
                self._cancel_room_tasks(room)
                player.finished = True
                room.winner = player.username
                room.finish_reason = FinishReason.WINNER
                room.finished_at = move_ts
                room.state = RoomState.FINISHED

            return MoveOutcome(
                room=room,
                player=player,
                step=step,
                article=next_article,
                won=won,
                article_timing=article_timing,
            )

    async def process_back(
        self,
        code: str,
        username: str,
        wiki: WikiClient,
        received_at: float | None = None,
    ) -> MoveOutcome:
        """Step back to the previous page on the player's navigation stack."""
        move_ts = received_at if received_at is not None else self._now()
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")

        async with room.lock:
            if room.state != RoomState.RUNNING:
                raise RoomError(
                    ErrorCode.WRONG_STATE,
                    "Moves are only allowed while a race is running.",
                )
            player = room.players.get(username)
            if player is None or player.permanently_removed or player.quit:
                raise RoomError(ErrorCode.WRONG_STATE, "Player is not active in this race.")
            if player.disqualified:
                raise RoomError(
                    ErrorCode.WRONG_STATE,
                    "You were disqualified for switching tabs.",
                )
            if player.finished:
                raise RoomError(ErrorCode.WRONG_STATE, "You have already finished.")
            if len(player.nav_stack) < 2:
                raise RoomError(
                    ErrorCode.INVALID_MOVE,
                    "Cannot go back from the starting article.",
                )
            if room.started_at is not None and (move_ts - room.started_at) >= RACE_TIME_LIMIT_SECONDS:
                raise RoomError(ErrorCode.WRONG_STATE, "The race time limit has expired.")
            stack_len = len(player.nav_stack)
            current_title = player.nav_stack[-1]
            prev_title = player.nav_stack[-2]

        try:
            prev_article, article_timing = await wiki.get_article_with_timing(prev_title)
        except WikiInvalidNamespaceError as exc:
            raise RoomError(ErrorCode.INVALID_NAMESPACE, str(exc)) from exc
        except WikiError as exc:
            raise RoomError(ErrorCode.WIKI_ERROR, str(exc)) from exc

        async with room.lock:
            if room.state != RoomState.RUNNING:
                raise RoomError(ErrorCode.WRONG_STATE, "The race has already finished.")
            player = room.players.get(username)
            if (
                player is None
                or player.permanently_removed
                or player.quit
                or player.disqualified
                or player.finished
            ):
                raise RoomError(ErrorCode.WRONG_STATE, "Move is no longer valid.")
            if len(player.nav_stack) != stack_len or player.nav_stack[-1] != current_title:
                raise RoomError(ErrorCode.WRONG_STATE, "Your current article changed.")
            if room.started_at is not None and (move_ts - room.started_at) >= RACE_TIME_LIMIT_SECONDS:
                raise RoomError(ErrorCode.WRONG_STATE, "The race time limit has expired.")

            player.nav_stack.pop()
            started_at = room.started_at if room.started_at is not None else move_ts
            elapsed_ms = max(0, int(round((move_ts - started_at) * 1000)))
            step = PathStep(
                title=prev_article.canonical_title,
                elapsed_ms=elapsed_ms,
                timestamp=move_ts,
            )
            player.path.append(step)
            player.clicks += 1

            return MoveOutcome(
                room=room,
                player=player,
                step=step,
                article=prev_article,
                won=False,
                article_timing=article_timing,
            )

    async def play_again(self, code: str, username: str) -> Room:
        """Reset a FINISHED room back to LOBBY and drop permanently removed players."""
        room = self.get_room(code)
        if room is None:
            raise RoomError(ErrorCode.ROOM_NOT_FOUND, f"Room '{code}' not found.")

        async with room.lock:
            if room.host != username:
                raise RoomError(ErrorCode.NOT_HOST, "Only the host can start a new round.")
            if room.state != RoomState.FINISHED:
                raise RoomError(ErrorCode.WRONG_STATE, "Play again is only available after a race finishes.")

            room.players = {
                name: player
                for name, player in room.players.items()
                if not player.permanently_removed and not player.quit
            }
            for player in room.players.values():
                player.path = []
                player.nav_stack = []
                player.clicks = 0
                player.finished = False
                player.disqualified = False
                player.in_flight_prefetches = 0
                player.avatar_change_timestamps.clear()

            self._cancel_room_tasks(room)
            room.state = RoomState.LOBBY
            room.started_at = None
            room.countdown_start_at = None
            room.finished_at = None
            room.finish_reason = None
            room.winner = None
            room.prefetch_timestamps.clear()
            return room

    async def timeout_race(
        self,
        code: str,
        force_now: float | None = None,
    ) -> GameOverMessage | None:
        """End a RUNNING race with FinishReason.TIMEOUT and no winner once time expires."""
        room = self.get_room(code)
        if room is None:
            return None

        async with room.lock:
            if room.state != RoomState.RUNNING or room.started_at is None:
                return None
            now = force_now if force_now is not None else self._now()
            if (now - room.started_at) < RACE_TIME_LIMIT_SECONDS:
                return None
            self._cancel_room_tasks(room)
            room.state = RoomState.FINISHED
            room.finish_reason = FinishReason.TIMEOUT
            room.winner = None
            room.finished_at = now
            return self.build_game_over_message(room)

    async def timeout_expired_races(self) -> list[tuple[str, GameOverMessage]]:
        """Transition all RUNNING rooms past RACE_TIME_LIMIT_SECONDS to FINISHED(TIMEOUT)."""
        now = self._now()
        timed_out: list[tuple[str, GameOverMessage]] = []
        for code, room in list(self.rooms.items()):
            async with room.lock:
                if (
                    room.state == RoomState.RUNNING
                    and room.started_at is not None
                    and (now - room.started_at) >= RACE_TIME_LIMIT_SECONDS
                ):
                    self._cancel_room_tasks(room)
                    room.state = RoomState.FINISHED
                    room.finish_reason = FinishReason.TIMEOUT
                    room.winner = None
                    room.finished_at = now
                    timed_out.append((code, self.build_game_over_message(room)))
        return timed_out

    async def authorize_prefetch(
        self,
        code: str,
        username: str,
        raw_title: str,
        wiki: WikiClient,
    ) -> str | None:
        """Validate prefetch eligibility and rate limits; return normalized title or None."""
        room = self.get_room(code)
        if room is None:
            return None
        if has_disallowed_namespace(raw_title):
            return None
        target = normalize_title(raw_title)
        if not target:
            return None

        now = self._now()
        async with room.lock:
            if room.state != RoomState.RUNNING:
                return None
            player = room.players.get(username)
            if (
                player is None
                or not player.connected
                or player.permanently_removed
                or player.quit
                or player.disqualified
                or player.finished
                or (not player.nav_stack and not player.path)
            ):
                return None
            if player.in_flight_prefetches >= 3:
                return None
            while room.prefetch_timestamps and (now - room.prefetch_timestamps[0]) >= 1.0:
                room.prefetch_timestamps.popleft()
            if len(room.prefetch_timestamps) >= 10:
                return None
            current_title = player.nav_stack[-1] if player.nav_stack else player.path[-1].title

        try:
            current_links = await wiki.get_article_links(current_title)
        except WikiError:
            return None

        now = self._now()
        async with room.lock:
            if room.state != RoomState.RUNNING:
                return None
            player = room.players.get(username)
            active_title = (
                player.nav_stack[-1]
                if player and player.nav_stack
                else (player.path[-1].title if player and player.path else "")
            )
            if (
                player is None
                or not player.connected
                or player.permanently_removed
                or player.quit
                or player.disqualified
                or player.finished
                or active_title != current_title
            ):
                return None
            if target not in current_links:
                return None
            if player.in_flight_prefetches >= 3:
                return None
            while room.prefetch_timestamps and (now - room.prefetch_timestamps[0]) >= 1.0:
                room.prefetch_timestamps.popleft()
            if len(room.prefetch_timestamps) >= 10:
                return None
            player.in_flight_prefetches += 1
            room.prefetch_timestamps.append(now)
            return target

    async def finish_prefetch(self, code: str, username: str) -> None:
        """Decrement per-player in-flight prefetch counter."""
        room = self.get_room(code)
        if room is None:
            return
        async with room.lock:
            player = room.players.get(username)
            if player is not None:
                player.in_flight_prefetches = max(0, player.in_flight_prefetches - 1)

    async def cleanup_expired(self) -> list[EvictedPlayerNotice]:
        """Evict expired disconnected players and delete stale/empty rooms."""
        now = self._now()
        notices: list[EvictedPlayerNotice] = []
        rooms_to_delete: list[str] = []

        for code, room in list(self.rooms.items()):
            async with room.lock:
                for username in list(room.players.keys()):
                    player = room.players[username]
                    if (
                        not player.connected
                        and not player.permanently_removed
                        and not player.quit
                        and player.disconnected_at is not None
                        and (now - player.disconnected_at) >= RECONNECT_GRACE_SECONDS
                    ):
                        if room.state == RoomState.LOBBY:
                            del room.players[username]
                        else:
                            player.permanently_removed = True
                        notices.append(
                            EvictedPlayerNotice(
                                room_code=code,
                                username=username,
                                host=room.host,
                                players=self.public_players(room),
                            )
                        )

                if (
                    room.state == RoomState.RUNNING
                    and room.started_at is not None
                    and (now - room.started_at) >= RACE_TIME_LIMIT_SECONDS
                ):
                    self._cancel_room_tasks(room)
                    room.state = RoomState.FINISHED
                    room.finish_reason = FinishReason.TIMEOUT
                    room.winner = None
                    room.finished_at = now

                if (
                    room.empty_since is not None
                    and (now - room.empty_since) >= EMPTY_ROOM_TTL_SECONDS
                ):
                    self._cancel_room_tasks(room)
                    rooms_to_delete.append(code)
                elif (
                    room.state == RoomState.FINISHED
                    and room.finished_at is not None
                    and (now - room.finished_at) >= FINISHED_ROOM_TTL_SECONDS
                ):
                    self._cancel_room_tasks(room)
                    rooms_to_delete.append(code)

        for code in rooms_to_delete:
            self.rooms.pop(code, None)

        return notices
