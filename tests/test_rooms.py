"""Tests for RoomManager: moves, concurrency race, room lifecycle, and room_state rules."""

from __future__ import annotations

import asyncio

import pytest
from pydantic import ValidationError

import app.rooms as rooms_mod
from app.models import (
    ArticleMode,
    ArticleSlot,
    AvatarConfig,
    ErrorCode,
    FinishReason,
    RoomState,
)
from app.rooms import (
    EMPTY_ROOM_TTL_SECONDS,
    MAX_PLAYERS_PER_ROOM,
    RECONNECT_GRACE_SECONDS,
    RoomError,
    RoomManager,
)
from tests.conftest import FakeClock, MockWikiClient


def _setup_graph_wiki(move_delay: float = 0.0) -> MockWikiClient:
    wiki = MockWikiClient(move_delay=move_delay)
    wiki.add_article("StartPage", ["MiddlePage", "US", "TargetPage"])
    wiki.add_article("MiddlePage", ["TargetPage", "StartPage"])
    wiki.add_article("TargetPage", ["StartPage"])
    wiki.add_article("OtherPage", ["StartPage"])
    wiki.add_redirect("US", "TargetPage")
    return wiki


@pytest.mark.anyio
async def test_move_validation_and_redirect_win_detection() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # Disallowed namespace rejected
    with pytest.raises(RoomError) as exc_ns:
        await rm.process_move(room.code, "alice", "File:Logo.png", wiki)
    assert exc_ns.value.code == ErrorCode.INVALID_NAMESPACE

    # Unlinked real article rejected
    with pytest.raises(RoomError) as exc_bad:
        await rm.process_move(room.code, "alice", "OtherPage", wiki)
    assert exc_bad.value.code == ErrorCode.INVALID_MOVE

    # Valid linked redirect ("US" -> "TargetPage") resolves to canonical title and wins
    clock.advance(2.5)
    outcome = await rm.process_move(room.code, "alice", "US#History", wiki, received_at=clock.now)
    assert outcome.won is True
    assert outcome.step.title == "TargetPage"
    assert outcome.step.elapsed_ms == 2500
    assert room.state == RoomState.FINISHED
    assert room.finish_reason == FinishReason.WINNER
    assert room.winner == "alice"

    # Subsequent move after win rejected with WRONG_STATE
    with pytest.raises(RoomError) as exc_state:
        await rm.process_move(room.code, "alice", "StartPage", wiki)
    assert exc_state.value.code == ErrorCode.WRONG_STATE


@pytest.mark.anyio
async def test_simultaneous_winning_moves_produce_single_winner() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki(move_delay=0.02)

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    clock.advance(1.2)
    results = await asyncio.gather(
        rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now),
        rm.process_move(room.code, "bob", "TargetPage", wiki, received_at=clock.now),
        return_exceptions=True,
    )

    wins = [r for r in results if not isinstance(r, BaseException)]
    errors = [r for r in results if isinstance(r, RoomError)]

    assert len(wins) == 1
    assert len(errors) == 1
    assert errors[0].code == ErrorCode.WRONG_STATE
    assert room.state == RoomState.FINISHED
    assert room.winner == wins[0].player.username


@pytest.mark.anyio
async def test_room_state_hides_article_and_path_in_lobby_and_countdown() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)

    start_article = await wiki.get_article("StartPage")

    # LOBBY: must be null / empty even if article is passed in
    lobby_state = rm.build_room_state_message(room, "alice", current_article=start_article)
    assert lobby_state.state == RoomState.LOBBY
    assert lobby_state.current_article is None
    assert lobby_state.your_path == []

    # COUNTDOWN: still must be null / empty
    await rm.prepare_countdown(room.code, "alice", wiki)
    countdown_state = rm.build_room_state_message(room, "alice", current_article=start_article)
    assert countdown_state.state == RoomState.COUNTDOWN
    assert countdown_state.current_article is None
    assert countdown_state.your_path == []
    assert countdown_state.countdown_start_at is not None


@pytest.mark.anyio
async def test_room_lifecycle_capacity_join_rules_reconnect_host_and_cleanup() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    for i in range(MAX_PLAYERS_PER_ROOM):
        await rm.join_or_reconnect(room.code, f"user{i}")

    # 9th player rejected
    with pytest.raises(RoomError) as exc_full:
        await rm.join_or_reconnect(room.code, "extra")
    assert exc_full.value.code == ErrorCode.ROOM_FULL

    # Duplicate live username rejected
    with pytest.raises(RoomError) as exc_dup:
        await rm.join_or_reconnect(room.code, "user0", is_existing_socket_live=lambda c, u: True)
    assert exc_dup.value.code == ErrorCode.DUPLICATE_USERNAME

    # Host disconnects -> host reassigned immediately to user1
    assert room.host == "user0"
    _, host_changed, abandoned = await rm.disconnect_player(room.code, "user0")
    assert host_changed is True
    assert abandoned is False
    assert room.host == "user1"

    # Configure and start race while user0 is within 60s grace window
    await rm.update_config(room.code, "user1", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "user1", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "user1", wiki)

    # New username cannot join during COUNTDOWN
    with pytest.raises(RoomError) as exc_prog:
        await rm.join_or_reconnect(room.code, "latecomer")
    assert exc_prog.value.code == ErrorCode.GAME_IN_PROGRESS

    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # Reconnect without token or with wrong token is rejected
    user0_token = room.players["user0"].reconnect_token
    assert len(user0_token) >= 32
    assert "reconnect_token" not in rm.public_players(room)[0].model_dump()

    with pytest.raises(RoomError) as exc_missing_tok:
        await rm.join_or_reconnect(
            room.code, "user0", is_existing_socket_live=lambda c, u: False
        )
    assert exc_missing_tok.value.code == ErrorCode.INVALID_TOKEN
    assert room.players["user0"].connected is False

    with pytest.raises(RoomError) as exc_bad_tok:
        await rm.join_or_reconnect(
            room.code,
            "user0",
            reconnect_token="wrong-token",
            is_existing_socket_live=lambda c, u: False,
        )
    assert exc_bad_tok.value.code == ErrorCode.INVALID_TOKEN
    assert room.players["user0"].connected is False

    # user0 reconnects within 60s with valid token and resumes
    _, reconnected_player, was_reconnect = await rm.join_or_reconnect(
        room.code,
        "user0",
        reconnect_token=user0_token,
        is_existing_socket_live=lambda c, u: False,
    )
    assert was_reconnect is True
    assert reconnected_player.connected is True
    assert reconnected_player.path[0].title == "StartPage"

    # Advance user0 by 1 click, then disconnect user0 past 60s grace window
    await rm.process_move(room.code, "user0", "MiddlePage", wiki)
    await rm.disconnect_player(room.code, "user0")
    clock.advance(RECONNECT_GRACE_SECONDS + 1.0)
    notices = await rm.cleanup_expired()
    assert any(n.username == "user0" for n in notices)
    assert room.players["user0"].permanently_removed is True

    # user1 wins -> results must include user0's path and unfinished state
    await rm.process_move(room.code, "user1", "TargetPage", wiki)
    results = rm.build_results(room)
    by_user = {r.username: r for r in results}
    assert by_user["user1"].finished is True
    assert by_user["user0"].finished is False
    assert [s.title for s in by_user["user0"].path] == ["StartPage", "MiddlePage"]

    # New username CAN join in FINISHED if slot available (user0 was permanently removed)
    _, newcomer, _ = await rm.join_or_reconnect(room.code, "newcomer")
    assert newcomer.username == "newcomer"

    # play_again resets paths/clicks/finished and drops permanently_removed user0
    await rm.play_again(room.code, "user1")
    assert room.state == RoomState.LOBBY
    assert "user0" not in room.players
    assert room.players["user1"].clicks == 0
    assert room.players["user1"].path == []
    assert room.players["user1"].finished is False


@pytest.mark.anyio
async def test_abandonment_and_empty_room_deletion() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # Last connected player drops -> game transitions to FINISHED(abandoned)
    _, _, abandoned = await rm.disconnect_player(room.code, "alice")
    assert abandoned is True
    assert room.state == RoomState.FINISHED
    assert room.finish_reason == FinishReason.ABANDONED
    assert room.winner is None

    # After 10 minutes empty, room is deleted
    clock.advance(EMPTY_ROOM_TTL_SECONDS + 1.0)
    await rm.cleanup_expired()
    assert rm.get_room(room.code) is None


@pytest.mark.anyio
async def test_leave_room_across_all_states_and_rules() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    # 1. LOBBY: player removed completely, host reassigned
    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")
    assert room.host == "alice"

    _, host_changed, abandoned = await rm.leave_room(room.code, "alice")
    assert host_changed is True
    assert abandoned is False
    assert room.host == "bob"
    assert "alice" not in room.players

    # Username is free to rejoin in LOBBY
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "carol")

    # 2. COUNTDOWN: quit keeps record with quit=True, blocks rejoin until LOBBY
    await rm.update_config(room.code, "bob", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "bob", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "bob", wiki)
    assert room.state == RoomState.COUNTDOWN

    _, host_changed_cd, abandoned_cd = await rm.leave_room(room.code, "carol")
    assert host_changed_cd is False
    assert abandoned_cd is False
    assert room.players["carol"].quit is True
    assert room.players["carol"].connected is False
    assert room.players["carol"].finished is False

    with pytest.raises(RoomError) as exc_cd_rejoin:
        await rm.join_or_reconnect(room.code, "carol")
    assert exc_cd_rejoin.value.code == ErrorCode.GAME_IN_PROGRESS

    clock.advance(3.0)
    await rm.start_race(room.code, wiki)
    assert room.state == RoomState.RUNNING

    # 3. RUNNING: host quits -> reassigns host, keeps path/clicks, 1 player left keeps running
    await rm.process_move(room.code, "bob", "MiddlePage", wiki, received_at=clock.now)
    _, host_changed_run, abandoned_run = await rm.leave_room(room.code, "bob")
    assert host_changed_run is True
    assert abandoned_run is False
    assert room.host == "alice"
    assert room.state == RoomState.RUNNING  # 1 connected player remaining -> NOT auto-win
    assert room.players["bob"].quit is True
    assert room.players["bob"].finished is False
    assert room.players["bob"].connected is False
    assert [s.title for s in room.players["bob"].path] == ["StartPage", "MiddlePage"]
    assert room.players["bob"].clicks == 1

    # Quit player cannot move or rejoin mid-round
    with pytest.raises(RoomError) as exc_move:
        await rm.process_move(room.code, "bob", "TargetPage", wiki)
    assert exc_move.value.code == ErrorCode.WRONG_STATE

    with pytest.raises(RoomError) as exc_rejoin:
        await rm.join_or_reconnect(room.code, "bob")
    assert exc_rejoin.value.code == ErrorCode.GAME_IN_PROGRESS

    # Cleanup must NOT fire timeout eviction for an already-quit player
    clock.advance(RECONNECT_GRACE_SECONDS + 5.0)
    notices = await rm.cleanup_expired()
    assert not any(n.username == "bob" for n in notices)

    # Alice finishes -> results include quit players (bob & carol) with quit=True
    await rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now)
    assert room.state == RoomState.FINISHED
    results = {r.username: r for r in rm.build_results(room)}
    assert results["alice"].finished is True
    assert results["alice"].quit is False
    assert results["bob"].finished is False
    assert results["bob"].quit is True
    assert [s.title for s in results["bob"].path] == ["StartPage", "MiddlePage"]
    assert results["carol"].quit is True

    # 4. FINISHED: play_again drops quit players and releases their usernames
    await rm.play_again(room.code, "alice")
    assert room.state == RoomState.LOBBY
    assert "bob" not in room.players
    assert "carol" not in room.players
    await rm.join_or_reconnect(room.code, "bob")

    # FINISHED leave_room removes player entirely
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)
    await rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now)
    assert room.state == RoomState.FINISHED
    await rm.leave_room(room.code, "bob")
    assert "bob" not in room.players


@pytest.mark.anyio
async def test_last_player_quits_mid_game_abandons_room() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    # In COUNTDOWN
    room1 = rm.create_room()
    await rm.join_or_reconnect(room1.code, "alice")
    await rm.update_config(room1.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room1.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room1.code, "alice", wiki)
    _, _, abandoned1 = await rm.leave_room(room1.code, "alice")
    assert abandoned1 is True
    assert room1.state == RoomState.FINISHED
    assert room1.finish_reason == FinishReason.ABANDONED

    # In RUNNING
    room2 = rm.create_room()
    await rm.join_or_reconnect(room2.code, "bob")
    await rm.update_config(room2.code, "bob", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room2.code, "bob", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room2.code, "bob", wiki)
    clock.advance(3.0)
    await rm.start_race(room2.code, wiki)
    _, _, abandoned2 = await rm.leave_room(room2.code, "bob")
    assert abandoned2 is True
    assert room2.state == RoomState.FINISHED
    assert room2.finish_reason == FinishReason.ABANDONED


@pytest.mark.anyio
async def test_prefetch_authorization_and_rate_limits() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)

    # Wrong state: LOBBY -> ignored
    assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) is None

    await rm.prepare_countdown(room.code, "alice", wiki)
    # Wrong state: COUNTDOWN -> ignored
    assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) is None

    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # Not in current allowed-link set -> ignored
    assert await rm.authorize_prefetch(room.code, "alice", "OtherPage", wiki) is None
    # Disallowed namespace -> ignored
    assert await rm.authorize_prefetch(room.code, "alice", "File:Foo.png", wiki) is None

    # Valid link up to 3 in-flight per player
    assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) == "MiddlePage"
    assert await rm.authorize_prefetch(room.code, "alice", "US", wiki) == "US"
    assert await rm.authorize_prefetch(room.code, "alice", "TargetPage", wiki) == "TargetPage"
    # 4th in-flight rejected silently
    assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) is None

    await rm.finish_prefetch(room.code, "alice")
    await rm.finish_prefetch(room.code, "alice")
    await rm.finish_prefetch(room.code, "alice")

    # Per-room 10/sec rate limit: we already used 3 in the current 1s window; allow 7 more, block 11th
    for _ in range(7):
        assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) == "MiddlePage"
        await rm.finish_prefetch(room.code, "alice")
    assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) is None

    # After 1.1s window passes, prefetch allowed again
    clock.advance(1.1)
    assert await rm.authorize_prefetch(room.code, "alice", "MiddlePage", wiki) == "MiddlePage"


@pytest.mark.anyio
async def test_tab_switch_disqualification_and_reset() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)

    # Non-host cannot change tab rule
    with pytest.raises(RoomError) as exc_info:
        await rm.set_tab_rule(room.code, "bob", True)
    assert exc_info.value.code == ErrorCode.NOT_HOST

    # Ignored when rule is disabled
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)
    _, changed_off, _ = await rm.disqualify_player(room.code, "bob")
    assert changed_off is False
    assert room.players["bob"].disqualified is False

    # Cannot change rule outside LOBBY
    with pytest.raises(RoomError) as exc_state:
        await rm.set_tab_rule(room.code, "alice", True)
    assert exc_state.value.code == ErrorCode.WRONG_STATE

    # Alice finishes round, play_again returns to LOBBY, enable rule and restart
    await rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now)
    await rm.play_again(room.code, "alice")
    await rm.set_tab_rule(room.code, "alice", True)
    assert room.disqualify_on_tab_switch is True

    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # Bob switches tabs -> disqualified, race continues for Alice
    _, changed_bob, abandoned_bob = await rm.disqualify_player(room.code, "bob")
    assert changed_bob is True
    assert abandoned_bob is False
    assert room.players["bob"].disqualified is True
    assert room.state == RoomState.RUNNING

    # Disqualified player cannot move or prefetch
    with pytest.raises(RoomError) as exc_move:
        await rm.process_move(room.code, "bob", "MiddlePage", wiki, received_at=clock.now)
    assert exc_move.value.code == ErrorCode.WRONG_STATE
    assert await rm.authorize_prefetch(room.code, "bob", "MiddlePage", wiki) is None

    # Last eligible active player disqualified -> race abandons
    _, changed_alice, abandoned_alice = await rm.disqualify_player(room.code, "alice")
    assert changed_alice is True
    assert abandoned_alice is True
    assert room.state == RoomState.FINISHED
    assert room.finish_reason == FinishReason.ABANDONED

    # play_again resets disqualified flags
    await rm.play_again(room.code, "alice")
    assert room.players["alice"].disqualified is False
    assert room.players["bob"].disqualified is False


@pytest.mark.anyio
async def test_back_move_stack_clicks_and_errors() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = MockWikiClient()
    wiki.add_article("StartPage", ["MiddlePage", "TargetPage"])
    wiki.add_article("MiddlePage", ["DeadEnd", "TargetPage"])
    wiki.add_article("DeadEnd", [])
    wiki.add_article("TargetPage", ["StartPage"])

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)

    # Wrong state: LOBBY and COUNTDOWN reject back moves
    with pytest.raises(RoomError) as exc_lobby:
        await rm.process_back(room.code, "alice", wiki)
    assert exc_lobby.value.code == ErrorCode.WRONG_STATE

    await rm.prepare_countdown(room.code, "alice", wiki)
    with pytest.raises(RoomError) as exc_cd:
        await rm.process_back(room.code, "alice", wiki)
    assert exc_cd.value.code == ErrorCode.WRONG_STATE

    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # At starting page: cannot go back
    with pytest.raises(RoomError) as exc_root:
        await rm.process_back(room.code, "alice", wiki)
    assert exc_root.value.code == ErrorCode.INVALID_MOVE

    # Forward StartPage -> MiddlePage -> DeadEnd (DeadEnd has no links back)
    clock.advance(1.0)
    await rm.process_move(room.code, "alice", "MiddlePage", wiki, received_at=clock.now)
    clock.advance(1.0)
    await rm.process_move(room.code, "alice", "DeadEnd", wiki, received_at=clock.now)
    alice = room.players["alice"]
    assert alice.nav_stack == ["StartPage", "MiddlePage", "DeadEnd"]
    assert alice.clicks == 2

    # Back from DeadEnd -> MiddlePage restores MiddlePage links and counts 1 click
    clock.advance(1.0)
    back1 = await rm.process_back(room.code, "alice", wiki, received_at=clock.now)
    assert back1.article.canonical_title == "MiddlePage"
    assert back1.won is False
    assert alice.clicks == 3
    assert alice.nav_stack == ["StartPage", "MiddlePage"]
    assert await rm.authorize_prefetch(room.code, "alice", "TargetPage", wiki) == "TargetPage"

    # Concurrent back + forward race on same player: one wins, one sees WRONG_STATE
    slow_wiki = MockWikiClient(move_delay=0.05)
    for title in ("StartPage", "MiddlePage", "DeadEnd", "TargetPage"):
        art = wiki.articles[title]
        slow_wiki.add_article(title, list(art.links))
    res_pair = await asyncio.gather(
        rm.process_back(room.code, "alice", slow_wiki),
        rm.process_move(room.code, "alice", "DeadEnd", slow_wiki),
        return_exceptions=True,
    )
    errors = [r for r in res_pair if isinstance(r, RoomError)]
    successes = [r for r in res_pair if not isinstance(r, RoomError)]
    assert len(successes) == 1
    assert len(errors) == 1
    assert errors[0].code == ErrorCode.WRONG_STATE

    # Reset cleanly to StartPage if concurrent move went to DeadEnd -> walk back to StartPage
    if alice.nav_stack == ["StartPage", "MiddlePage", "DeadEnd"]:
        await rm.process_back(room.code, "alice", wiki, received_at=clock.now)
        await rm.process_back(room.code, "alice", wiki, received_at=clock.now)
    assert alice.nav_stack == ["StartPage"]
    clicks_at_start = alice.clicks

    # Cannot go back past StartPage
    with pytest.raises(RoomError) as exc_start:
        await rm.process_back(room.code, "alice", wiki)
    assert exc_start.value.code == ErrorCode.INVALID_MOVE
    assert alice.clicks == clicks_at_start

    # Disqualified player cannot go back
    room.disqualify_on_tab_switch = True
    await rm.disqualify_player(room.code, "bob")
    with pytest.raises(RoomError) as exc_dq:
        await rm.process_back(room.code, "bob", wiki)
    assert exc_dq.value.code == ErrorCode.WRONG_STATE

    # Alice reaches TargetPage -> full route in results preserves backtracked steps
    clock.advance(1.0)
    win = await rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now)
    assert win.won is True
    results = {r.username: r for r in rm.build_results(room)}
    route = [s.title for s in results["alice"].path]
    assert route[0] == "StartPage"
    assert route[-1] == "TargetPage"
    assert len(route) == alice.clicks + 1

    # Finished race rejects back
    with pytest.raises(RoomError) as exc_fin:
        await rm.process_back(room.code, "alice", wiki)
    assert exc_fin.value.code == ErrorCode.WRONG_STATE


@pytest.mark.anyio
async def test_race_time_limit_timeout_and_failure_cases(monkeypatch) -> None:
    assert rooms_mod.RACE_TIME_LIMIT_SECONDS == 600.0
    monkeypatch.setattr(rooms_mod, "RACE_TIME_LIMIT_SECONDS", 600.0)

    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # Before 10 minutes elapses, timeout_race / timeout_expired_races are no-ops
    clock.advance(599.0)
    assert await rm.timeout_race(room.code) is None
    assert await rm.timeout_expired_races() == []
    assert room.state == RoomState.RUNNING

    # Reaching the 10-minute mark rejects late moves and backs before timeout task runs
    clock.advance(1.0)
    await rm.process_move(room.code, "alice", "MiddlePage", wiki, received_at=clock.now - 10.0)
    with pytest.raises(RoomError) as exc_move_late:
        await rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now)
    assert exc_move_late.value.code == ErrorCode.WRONG_STATE
    with pytest.raises(RoomError) as exc_back_late:
        await rm.process_back(room.code, "alice", wiki, received_at=clock.now)
    assert exc_back_late.value.code == ErrorCode.WRONG_STATE

    # timeout_race transitions RUNNING -> FINISHED with FinishReason.TIMEOUT and no winner
    game_over = await rm.timeout_race(room.code)
    assert game_over is not None
    assert game_over.reason == FinishReason.TIMEOUT
    assert game_over.winner is None
    assert room.state == RoomState.FINISHED
    assert room.finish_reason == FinishReason.TIMEOUT
    assert room.winner is None
    assert all(not r.finished for r in game_over.results)

    # Idempotent: calling timeout_race again on FINISHED room returns None
    assert await rm.timeout_race(room.code) is None

    # play_again returns timed-out room to LOBBY
    await rm.play_again(room.code, "alice")
    assert room.state == RoomState.LOBBY

    # Configurable limit + timeout_expired_races / cleanup_expired safety check
    monkeypatch.setattr(rooms_mod, "RACE_TIME_LIMIT_SECONDS", 120.0)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)
    clock.advance(120.0)
    expired = await rm.timeout_expired_races()
    assert len(expired) == 1
    assert expired[0][0] == room.code
    assert expired[0][1].reason == FinishReason.TIMEOUT
    assert expired[0][1].winner is None


@pytest.mark.anyio
async def test_tab_switch_grace_and_disconnect_persistence() -> None:
    assert rooms_mod.TAB_SWITCH_GRACE_SECONDS == 3.0
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")
    await rm.set_tab_rule(room.code, "alice", True)
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    clock.advance(3.0)
    await rm.start_race(room.code, wiki)

    # 1. Hide tab then return before 3 seconds -> not disqualified
    _, hidden_at = await rm.mark_tab_hidden(room.code, "bob")
    assert hidden_at is not None
    # Duplicate hidden event does not reset timer
    _, dup_hidden = await rm.mark_tab_hidden(room.code, "bob")
    assert dup_hidden is None

    clock.advance(2.5)
    # Disqualify check before 3s does not fire
    _, dq_early, _ = await rm.disqualify_player(room.code, "bob", expected_hidden_at=hidden_at)
    assert dq_early is False

    # Bob returns before 3s
    _, should_dq, _ = await rm.mark_tab_visible(room.code, "bob")
    assert should_dq is False
    assert room.players["bob"].tab_hidden_at is None
    assert room.players["bob"].disqualified is False

    # Even if old expected_hidden_at task checks later, it no-ops because Bob returned in time
    clock.advance(2.0)
    _, dq_stale, _ = await rm.disqualify_player(room.code, "bob", expected_hidden_at=hidden_at)
    assert dq_stale is False

    # 2. Hide tab and disconnect -> disconnecting must NOT clear tab_hidden_at
    _, hidden_at2 = await rm.mark_tab_hidden(room.code, "bob")
    assert hidden_at2 is not None
    await rm.disconnect_player(room.code, "bob")
    assert room.players["bob"].connected is False
    assert room.players["bob"].tab_hidden_at == hidden_at2

    # After 3.0s while disconnected -> disqualified
    clock.advance(3.0)
    _, dq_after_disc, abandoned = await rm.disqualify_player(
        room.code, "bob", expected_hidden_at=hidden_at2
    )
    assert dq_after_disc is True
    assert abandoned is False
    assert room.players["bob"].disqualified is True


@pytest.mark.anyio
async def test_avatar_validation_state_lock_and_rate_limit() -> None:
    # Schema rejects unknown keys, invalid IDs, and SVG/markup
    with pytest.raises(ValidationError):
        AvatarConfig(head="round", unknown_key="nope")  # type: ignore[call-arg]
    with pytest.raises(ValidationError):
        AvatarConfig(head="triangle")
    with pytest.raises(ValidationError):
        AvatarConfig(hair="<svg><script>alert(1)</script></svg>")
    with pytest.raises(ValidationError):
        AvatarConfig(face_color="#000000")

    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = _setup_graph_wiki()

    room = rm.create_room()
    await rm.join_or_reconnect(room.code, "alice")
    await rm.join_or_reconnect(room.code, "bob")

    custom_av = AvatarConfig(
        head="oval",
        eyes="wink",
        eyebrows="arched",
        mouth="cat",
        hair="spiky",
        accessory="cap",
        face_color="#754524",
        bg_color="#ede9fe",
    )
    await rm.set_avatar(room.code, "alice", custom_av)
    alice_pub = next(p for p in rm.public_players(room) if p.username == "alice")
    assert alice_pub.avatar == custom_av

    # Rate limit: 10 changes allowed in 10s window, 11th blocked; bob unaffected
    for i in range(9):
        mouth = "smile" if i % 2 == 0 else "grin"
        await rm.set_avatar(room.code, "alice", custom_av.model_copy(update={"mouth": mouth}))
    with pytest.raises(RoomError) as exc_rl:
        await rm.set_avatar(room.code, "alice", custom_av)
    assert exc_rl.value.code == ErrorCode.RATE_LIMITED

    await rm.set_avatar(room.code, "bob", AvatarConfig(head="square"))
    clock.advance(10.1)
    await rm.set_avatar(room.code, "alice", custom_av)

    # Locked from COUNTDOWN through FINISHED until play_again
    await rm.update_config(room.code, "alice", ArticleSlot.START, ArticleMode.MANUAL, "StartPage", wiki)
    await rm.update_config(room.code, "alice", ArticleSlot.END, ArticleMode.MANUAL, "TargetPage", wiki)
    await rm.prepare_countdown(room.code, "alice", wiki)
    with pytest.raises(RoomError) as exc_cd:
        await rm.set_avatar(room.code, "alice", AvatarConfig(head="square"))
    assert exc_cd.value.code == ErrorCode.WRONG_STATE

    clock.advance(3.0)
    await rm.start_race(room.code, wiki)
    with pytest.raises(RoomError) as exc_run:
        await rm.set_avatar(room.code, "alice", AvatarConfig(head="square"))
    assert exc_run.value.code == ErrorCode.WRONG_STATE

    await rm.process_move(room.code, "alice", "TargetPage", wiki, received_at=clock.now)
    with pytest.raises(RoomError) as exc_fin:
        await rm.set_avatar(room.code, "alice", AvatarConfig(head="square"))
    assert exc_fin.value.code == ErrorCode.WRONG_STATE

    # play_again preserves avatar and unlocks editing
    await rm.play_again(room.code, "alice")
    assert room.players["alice"].avatar == custom_av
    await rm.set_avatar(room.code, "alice", AvatarConfig(head="square", hair="none"))
    assert room.players["alice"].avatar.head == "square"

    # Expanded Step B options validate on server through avatar_options.json
    step_b_av = AvatarConfig(
        head="oval",
        eyes="x_eyes",
        eyebrows="none",
        mouth="tongue",
        hair="parted",
        accessory="none",
        face_color="#fce5d4",
        bg_color="#c7d2fe",
    )
    await rm.set_avatar(room.code, "bob", step_b_av)
    assert room.players["bob"].avatar == step_b_av
    for eye_id in ("squint", "side_eye", "stars"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"eyes": eye_id}))
    for brow_id in ("thick", "unibrow", "worried"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"eyebrows": brow_id}))
    clock.advance(10.1)
    for mouth_id in ("cat", "fangs", "frown", "zigzag"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"mouth": mouth_id}))

    # Expanded Step C options (facial_hair & face_details default to "none" and validate cleanly)
    assert AvatarConfig(head="oval").facial_hair == "none"
    assert AvatarConfig(head="oval").face_details == "none"
    clock.advance(10.1)
    for fh_id in ("handlebar", "walrus", "goatee", "full_beard"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"facial_hair": fh_id}))
    for det_id in ("freckles", "tears", "sweat", "bandage"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"face_details": det_id}))
    with pytest.raises(ValidationError):
        AvatarConfig(facial_hair="invalid_beard_99")
    with pytest.raises(ValidationError):
        AvatarConfig(face_details="scar")

    # Batch 1: hair_color and eye_color defaults + allow-list validation
    assert AvatarConfig(head="oval").hair_color == "#2a262c"
    assert AvatarConfig(head="oval").eye_color == "#1b1c1f"
    await rm.set_avatar(
        room.code,
        "bob",
        step_b_av.model_copy(update={"hair_color": "#dc2626", "eye_color": "#2563eb"}),
    )
    with pytest.raises(ValidationError):
        AvatarConfig(hair_color="#123456")
    with pytest.raises(ValidationError):
        AvatarConfig(eye_color="#123456")

    # Batch 2: two-tone hair, gradient/transparent backgrounds, and fun skin colours
    clock.advance(10.1)
    for hc in ("split_bw", "ombre_sunset"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"hair_color": hc}))
    for bg in ("transparent", "grad_sunrise", "grad_cosmos"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"bg_color": bg}))
    await rm.set_avatar(
        room.code,
        "bob",
        step_b_av.model_copy(update={"face_color": "#a7f3d0", "eye_color": "#06b6d4"}),
    )

    # Batch 3: 10 head shapes, 7 nose styles (default "none"), 20 eyes, 14 eyebrows, 24 mouths
    assert AvatarConfig(head="oval").nose == "none"
    clock.advance(10.1)
    for h in ("wide", "long", "heart", "diamond", "pear", "chiseled", "hex"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"head": h}))
    for n in ("button", "clown", "snub"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"nose": n}))
    clock.advance(10.1)
    for e in ("hearts", "cyclops", "cat_eyes", "money"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"eyes": e}))
    for eb in ("skeptical", "round_dots", "bushy", "angled"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"eyebrows": eb}))
    clock.advance(10.1)
    for m in ("big_grin", "bubblegum", "robo_grille", "zipper"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"mouth": m}))
    with pytest.raises(ValidationError):
        AvatarConfig(nose="pinocchio")

    # Batch 4: 30 hairstyles and 12 facial hair styles
    clock.advance(10.1)
    for hair_id in ("afro", "coily", "braids", "locs", "mohawk", "curtains", "single_curl", "high_ponytail", "twin_buns", "bald_shine"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"hair": hair_id}))
    clock.advance(10.1)
    for fh_id in ("chevron", "pencil", "dali", "soul_patch", "anchor", "chinstrap", "mutton_chops"):
        await rm.set_avatar(room.code, "bob", step_b_av.model_copy(update={"facial_hair": fh_id}))
    with pytest.raises(ValidationError):
        AvatarConfig(hair="mullet_999")

    # Batch 5: independent eyewear (15), headwear (21), earrings (7), face_details (10) & legacy migration
    assert AvatarConfig(head="oval", accessory="cap").headwear == "cap"
    assert AvatarConfig(head="oval", accessory="blush").face_details == "blush"
    assert AvatarConfig(head="oval", accessory="earrings").earrings == "hoops"
    with pytest.raises(ValidationError):
        AvatarConfig(accessory="not_valid")

    clock.advance(10.1)
    combo_b5 = step_b_av.model_copy(
        update={
            "eyewear": "aviators",
            "headwear": "crown",
            "earrings": "stars",
            "face_details": "scar_eye",
        }
    )
    await rm.set_avatar(room.code, "bob", combo_b5)
    assert room.players["bob"].avatar == combo_b5
    for hw in ("beanie", "halo", "horns", "cat_ears", "bow", "headphones", "turban", "hijab"):
        await rm.set_avatar(room.code, "bob", combo_b5.model_copy(update={"headwear": hw}))
    clock.advance(10.1)
    for ew in ("star_shades", "visor", "monocle", "eyepatch", "kamina"):
        await rm.set_avatar(room.code, "bob", combo_b5.model_copy(update={"eyewear": ew}))
    for fd in ("blush", "scar_cheek", "paint_tiger", "paint_star"):
        await rm.set_avatar(room.code, "bob", combo_b5.model_copy(update={"face_details": fd}))

    # Batch 6: line_style (4), outline_color (10), doodle backgrounds (5) + defaults
    assert AvatarConfig(head="oval").line_style == "clean"
    assert AvatarConfig(head="oval").outline_color == "auto"
    clock.advance(10.1)
    for ls in ("clean", "marker", "sketchy", "dotted"):
        await rm.set_avatar(room.code, "bob", combo_b5.model_copy(update={"line_style": ls}))
    for oc in ("auto", "inverted", "#2563eb", "#db2777"):
        await rm.set_avatar(room.code, "bob", combo_b5.model_copy(update={"outline_color": oc}))
    clock.advance(10.1)
    for dbg in ("doodle_grid", "doodle_paper", "doodle_stars", "doodle_sparkles", "doodle_speed"):
        await rm.set_avatar(room.code, "bob", combo_b5.model_copy(update={"bg_color": dbg}))
    with pytest.raises(ValidationError):
        AvatarConfig(line_style="neon")
    with pytest.raises(ValidationError):
        AvatarConfig(outline_color="rainbow")







