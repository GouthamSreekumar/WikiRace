"""End-to-end FastAPI & WebSocket tests with mocked Wikipedia client."""

from __future__ import annotations

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import app.main as main_mod
import app.rooms as rooms_mod
from app import ws_handlers
from app.main import create_app
from app.rooms import RoomManager
from tests.conftest import FakeClock, MockWikiClient


def _build_test_client() -> tuple[TestClient, RoomManager, MockWikiClient]:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = MockWikiClient()
    wiki.add_article("Alpha", ["Beta", "Gamma"])
    wiki.add_article("Beta", ["Gamma", "Alpha"])
    wiki.add_article("Gamma", ["Alpha"])
    wiki.search_map["Alp"] = ["Alpha"]
    wiki.random_queue = ["Alpha", "Gamma"]
    app = create_app(room_manager=rm, wiki_client=wiki)
    return TestClient(app), rm, wiki


def test_http_room_and_search_endpoints() -> None:
    client, _, _ = _build_test_client()
    with client:
        idx = client.get("/")
        assert idx.status_code == 200
        csp = idx.headers.get("Content-Security-Policy", "")
        assert "script-src 'self'" in csp
        assert "connect-src 'self' ws: wss:" in csp
        assert "*.wikimedia.org" in csp
        assert "object-src 'none'" in csp

        res = client.post("/api/rooms")
        assert res.status_code == 201
        code = res.json()["code"]
        assert len(code) == 6

        info = client.get(f"/api/rooms/{code}")
        assert info.status_code == 200
        assert info.json()["state"] == "LOBBY"

        missing = client.get("/api/rooms/ZZZZZZ")
        assert missing.status_code == 404

        search = client.get("/api/wiki/search", params={"q": "Alp"})
        assert search.status_code == 200
        assert search.json()["results"] == ["Alpha"]

        # Shared avatar option list & test page scripts load in strict order under CSP
        opt_js = client.get("/static/avatar-options.js")
        assert opt_js.status_code == 200
        assert "application/javascript" in opt_js.headers["content-type"]
        assert "window.WikiRaceAvatarOptions=" in opt_js.text
        assert "script-src 'self'" in opt_js.headers.get("Content-Security-Policy", "")

        assert client.get("/static/avatar.js").status_code == 200
        assert client.get("/static/avatar-test.js").status_code == 200
        assert client.get("/favicon.ico").status_code == 204

        test_html = client.get("/static/avatar-test.html")
        assert test_html.status_code == 200
        pos_opts = test_html.text.index("/static/avatar-options.js")
        pos_av = test_html.text.index("/static/avatar.js")
        pos_test = test_html.text.index("/static/avatar-test.js")
        assert pos_opts < pos_av < pos_test


def test_websocket_full_race_flow_and_refresh_reconnect() -> None:
    client, rm, _ = _build_test_client()
    with client:
        code = client.post("/api/rooms").json()["code"]

        with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
            state_alice = ws_alice.receive_json()
            assert state_alice["type"] == "room_state"
            assert state_alice["host"] == "alice"
            assert state_alice["current_article"] is None
            assert state_alice["your_path"] == []
            assert isinstance(state_alice["reconnect_token"], str) and state_alice["reconnect_token"]

            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                state_bob = ws_bob.receive_json()
                assert state_bob["type"] == "room_state"
                bob_token = state_bob["reconnect_token"]
                assert isinstance(bob_token, str) and bob_token != state_alice["reconnect_token"]
                joined_notice = ws_alice.receive_json()
                assert joined_notice["type"] == "player_joined"
                assert joined_notice["username"] == "bob"
                assert all("reconnect_token" not in p for p in joined_notice["players"])

                # Duplicate live username rejected
                with client.websocket_connect(f"/ws/{code}?username=bob") as ws_dup:
                    err = ws_dup.receive_json()
                    assert err["type"] == "error"
                    assert err["code"] == "duplicate_username"

                # Non-host cannot configure
                ws_bob.send_json(
                    {
                        "type": "update_config",
                        "slot": "start",
                        "mode": "manual",
                        "title": "Alpha",
                    }
                )
                err_host = ws_bob.receive_json()
                assert err_host["type"] == "error"
                assert err_host["code"] == "not_host"

                # Host configures start & end
                ws_alice.send_json(
                    {
                        "type": "update_config",
                        "slot": "start",
                        "mode": "manual",
                        "title": "Alpha",
                    }
                )
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"

                ws_alice.send_json(
                    {
                        "type": "update_config",
                        "slot": "end",
                        "mode": "manual",
                        "title": "Gamma",
                    }
                )
                cfg_alice = ws_alice.receive_json()
                cfg_bob = ws_bob.receive_json()
                assert cfg_alice["type"] == "config_updated"
                assert cfg_alice["end"]["title"] == "Gamma"
                assert cfg_alice["end"]["description"] == "Wikipedia article about Gamma"
                assert "Gamma is a Wikipedia article" in cfg_alice["end"]["extract"]
                assert cfg_bob["type"] == "config_updated"

                # Host starts countdown (start_at + server_now)
                ws_alice.send_json({"type": "start_game"})
                cd_alice = ws_alice.receive_json()
                cd_bob = ws_bob.receive_json()
                assert cd_alice["type"] == "countdown_started"
                assert cd_alice["start_at"] > cd_alice["server_now"]
                assert cd_bob["type"] == "countdown_started"

                # Wait for countdown task to emit game_started
                gs_alice = ws_alice.receive_json()
                gs_bob = ws_bob.receive_json()
                assert gs_alice["type"] == "game_started"
                assert gs_alice["end_summary"]["title"] == "Gamma"
                assert gs_alice["end_summary"]["description"] == "Wikipedia article about Gamma"
                assert gs_alice["article"]["title"] == "Alpha"
                assert gs_alice["article"]["stylesheets"] == [
                    "https://en.wikipedia.org/w/load.php?modules=site.styles&skin=vector"
                ]
                assert gs_bob["type"] == "game_started"

                # Alice moves Alpha -> Beta
                ws_alice.send_json({"type": "move", "title": "Beta"})
                ma_alice = ws_alice.receive_json()
                assert ma_alice["type"] == "move_accepted"
                assert ma_alice["clicks"] == 1
                assert ma_alice["article"]["title"] == "Beta"

                prog_alice = ws_alice.receive_json()
                prog_bob = ws_bob.receive_json()
                assert prog_alice["type"] == "player_progress"
                assert "path" not in prog_bob

                # Alice moves Beta -> Gamma (wins!)
                ws_alice.send_json({"type": "move", "title": "Gamma"})
                assert ws_alice.receive_json()["type"] == "move_accepted"
                assert ws_alice.receive_json()["type"] == "player_progress"
                assert ws_bob.receive_json()["type"] == "player_progress"

                go_alice = ws_alice.receive_json()
                go_bob = ws_bob.receive_json()
                assert go_alice["type"] == "game_over"
                assert go_alice["reason"] == "winner"
                assert go_alice["winner"] == "alice"
                results_by_user = {r["username"]: r for r in go_alice["results"]}
                assert results_by_user["alice"]["finished"] is True
                assert results_by_user["bob"]["finished"] is False
                assert [s["title"] for s in results_by_user["bob"]["path"]] == ["Alpha"]
                assert go_bob["winner"] == "alice"

                # Play again returns everyone to lobby
                ws_alice.send_json({"type": "play_again"})
                rs_alice = ws_alice.receive_json()
                rs_bob = ws_bob.receive_json()
                assert rs_alice["type"] == "room_state"
                assert rs_alice["state"] == "LOBBY"
                assert rs_alice["current_article"] is None
                assert rs_bob["state"] == "LOBBY"

            # Bob disconnected cleanly -> alice gets player_left(permanent=False)
            left_msg = ws_alice.receive_json()
            assert left_msg["type"] == "player_left"
            assert left_msg["username"] == "bob"
            assert left_msg["permanent"] is False

            # Bob reconnects within grace window using his reconnect token as first WS message
            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob_re:
                ws_bob_re.send_json({"type": "auth", "token": bob_token})
                re_state = ws_bob_re.receive_json()
                assert re_state["type"] == "room_state"
                assert re_state["reconnect_token"] is None
                re_notice = ws_alice.receive_json()
                assert re_notice["type"] == "player_reconnected"
                assert re_notice["username"] == "bob"


def test_websocket_leave_room_no_duplicate_player_left() -> None:
    client, rm, _ = _build_test_client()
    with client:
        code = client.post("/api/rooms").json()["code"]

        with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
            assert ws_bob.receive_json()["type"] == "room_state"

            with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
                assert ws_alice.receive_json()["type"] == "room_state"
                assert ws_bob.receive_json()["type"] == "player_joined"

                # Bob (host) sends leave_room, then bob stays? No: alice sends leave_room while bob stays
                ws_alice.send_json({"type": "leave_room"})

            left_msg = ws_bob.receive_json()
            assert left_msg["type"] == "player_left"
            assert left_msg["username"] == "alice"
            assert left_msg["permanent"] is True
            assert left_msg["reason"] == "quit"
            assert left_msg["host"] == "bob"

            # Alice rejoins in LOBBY, then bob (host) quits mid-race
            with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice2:
                assert ws_alice2.receive_json()["type"] == "room_state"
                assert ws_bob.receive_json()["type"] == "player_joined"

                ws_bob.send_json(
                    {"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"}
                )
                assert ws_bob.receive_json()["type"] == "config_updated"
                assert ws_alice2.receive_json()["type"] == "config_updated"

                ws_bob.send_json(
                    {"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"}
                )
                assert ws_bob.receive_json()["type"] == "config_updated"
                assert ws_alice2.receive_json()["type"] == "config_updated"

                ws_bob.send_json({"type": "start_game"})
                assert ws_bob.receive_json()["type"] == "countdown_started"
                assert ws_alice2.receive_json()["type"] == "countdown_started"
                assert ws_bob.receive_json()["type"] == "game_started"
                assert ws_alice2.receive_json()["type"] == "game_started"

                # Bob (host) sends leave_room mid-race, then ws_bob closes too (delayed close)
                ws_bob.send_json({"type": "leave_room"})
                ws_bob.close()

                # Alice must see exactly ONE player_left(reason="quit", host="alice")
                quit_msg = ws_alice2.receive_json()
                assert quit_msg["type"] == "player_left"
                assert quit_msg["username"] == "bob"
                assert quit_msg["permanent"] is True
                assert quit_msg["reason"] == "quit"
                assert quit_msg["host"] == "alice"
                bob_entry = next(p for p in quit_msg["players"] if p["username"] == "bob")
                assert bob_entry["quit"] is True
                assert bob_entry["connected"] is False

                # Alice finishes race -> confirms no duplicate player_left queued before progress/game_over
                ws_alice2.send_json({"type": "move", "title": "Gamma"})
                assert ws_alice2.receive_json()["type"] == "move_accepted"
                assert ws_alice2.receive_json()["type"] == "player_progress"
                go = ws_alice2.receive_json()
                assert go["type"] == "game_over"
                results = {r["username"]: r for r in go["results"]}
                assert results["bob"]["quit"] is True
                assert results["bob"]["finished"] is False


def test_websocket_prefetch_is_silent_and_never_changes_clicks(monkeypatch) -> None:
    client, rm, _ = _build_test_client()
    monkeypatch.setenv("DEBUG_STATS_TOKEN", "secret123")
    with client:
        # /debug/stats auth check
        assert client.get("/debug/stats").status_code == 403
        stats_res = client.get("/debug/stats", params={"token": "secret123"})
        assert stats_res.status_code == 200
        assert "Server-Timing" in stats_res.headers

        # Index serves content-hashed static assets with long cache headers
        idx = client.get("/")
        assert idx.status_code == 200
        assert "/static/app." in idx.text
        assert "/static/style." in idx.text

        code = client.post("/api/rooms").json()["code"]
        with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
            assert ws_alice.receive_json()["type"] == "room_state"
            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                assert ws_bob.receive_json()["type"] == "room_state"
                assert ws_alice.receive_json()["type"] == "player_joined"

                ws_alice.send_json(
                    {"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"}
                )
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"

                ws_alice.send_json(
                    {"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"}
                )
                cfg_alice = ws_alice.receive_json()
                cfg_bob = ws_bob.receive_json()
                assert cfg_alice["type"] == "config_updated"
                assert cfg_alice["end"]["title"] == "Gamma"
                assert cfg_alice["end"]["description"] == "Wikipedia article about Gamma"
                assert "Gamma is a Wikipedia article" in cfg_alice["end"]["extract"]
                assert cfg_bob["type"] == "config_updated"

                ws_alice.send_json({"type": "start_game"})
                assert ws_alice.receive_json()["type"] == "countdown_started"
                assert ws_bob.receive_json()["type"] == "countdown_started"
                assert ws_alice.receive_json()["type"] == "game_started"
                assert ws_bob.receive_json()["type"] == "game_started"

                # Alice sends prefetch for valid link Beta and invalid link Missing
                ws_alice.send_json({"type": "prefetch", "title": "Beta"})
                ws_alice.send_json({"type": "prefetch", "title": "NotLinked"})

                # Neither alice nor bob gets a message or click increment; next real move works normally
                ws_alice.send_json({"type": "move", "title": "Gamma"})
                ma = ws_alice.receive_json()
                assert ma["type"] == "move_accepted"
                assert ma["clicks"] == 1
                assert ws_alice.receive_json()["type"] == "player_progress"
                assert ws_bob.receive_json()["type"] == "player_progress"
                go = ws_alice.receive_json()
                assert go["type"] == "game_over"
                assert go["winner"] == "alice"
                alice_res = next(r for r in go["results"] if r["username"] == "alice")
                assert alice_res["clicks"] == 1
                assert [s["title"] for s in alice_res["path"]] == ["Alpha", "Gamma"]


def test_websocket_tab_switch_disqualification(monkeypatch) -> None:
    monkeypatch.setattr(rooms_mod, "TAB_SWITCH_GRACE_SECONDS", 0.15)
    client, rm, _ = _build_test_client()
    with client:
        code = client.post("/api/rooms").json()["code"]
        with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
            rs_alice = ws_alice.receive_json()
            assert rs_alice["type"] == "room_state"
            assert rs_alice["disqualify_on_tab_switch"] is False

            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                rs_bob = ws_bob.receive_json()
                assert rs_bob["type"] == "room_state"
                bob_token = rs_bob["reconnect_token"]
                assert ws_alice.receive_json()["type"] == "player_joined"

                # Non-host rejected
                ws_bob.send_json({"type": "set_tab_rule", "enabled": True})
                err_bob = ws_bob.receive_json()
                assert err_bob["type"] == "error"
                assert err_bob["code"] == "not_host"

                # Host enables tab-switch rule
                ws_alice.send_json({"type": "set_tab_rule", "enabled": True})
                cfg_alice = ws_alice.receive_json()
                cfg_bob = ws_bob.receive_json()
                assert cfg_alice["type"] == "config_updated"
                assert cfg_alice["disqualify_on_tab_switch"] is True
                assert cfg_bob["disqualify_on_tab_switch"] is True

                ws_alice.send_json(
                    {"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"}
                )
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"
                ws_alice.send_json(
                    {"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"}
                )
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"

                ws_alice.send_json({"type": "start_game"})
                assert ws_alice.receive_json()["type"] == "countdown_started"
                assert ws_bob.receive_json()["type"] == "countdown_started"
                gs_alice = ws_alice.receive_json()
                gs_bob = ws_bob.receive_json()
                assert gs_alice["type"] == "game_started"
                assert gs_alice["disqualify_on_tab_switch"] is True
                assert gs_bob["disqualify_on_tab_switch"] is True

                # 1. Bob hides tab then returns before grace expires -> NOT disqualified
                ws_bob.send_json({"type": "tab_hidden"})
                ws_bob.send_json({"type": "tab_visible"})
                ws_bob.send_json({"type": "move", "title": "Beta"})
                assert ws_bob.receive_json()["type"] == "move_accepted"
                assert ws_alice.receive_json()["type"] == "player_progress"
                assert ws_bob.receive_json()["type"] == "player_progress"

                # 2. Bob hides tab and disconnects -> grace timer MUST keep running and DQ Bob
                ws_bob.send_json({"type": "tab_hidden"})

            left_msg = ws_alice.receive_json()
            assert left_msg["type"] == "player_left"
            assert left_msg["username"] == "bob"

            dq_alice = ws_alice.receive_json()
            assert dq_alice["type"] == "player_disqualified"
            assert dq_alice["username"] == "bob"
            assert next(p for p in dq_alice["players"] if p["username"] == "bob")["disqualified"] is True

            # Bob reconnects -> room_state reflects disqualified=True and moves are rejected
            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob_re:
                ws_bob_re.send_json({"type": "auth", "token": bob_token})
                re_state = ws_bob_re.receive_json()
                assert re_state["type"] == "room_state"
                assert next(p for p in re_state["players"] if p["username"] == "bob")["disqualified"] is True
                assert ws_alice.receive_json()["type"] == "player_reconnected"

                ws_bob_re.send_json({"type": "move", "title": "Alpha"})
                move_err = ws_bob_re.receive_json()
                assert move_err["type"] == "error"
                assert move_err["code"] == "wrong_state"

                # Alice finishes normally and Bob is marked disqualified in results
                ws_alice.send_json({"type": "move", "title": "Gamma"})
                assert ws_alice.receive_json()["type"] == "move_accepted"
                assert ws_alice.receive_json()["type"] == "player_progress"
                assert ws_bob_re.receive_json()["type"] == "player_progress"
                go = ws_alice.receive_json()
                assert go["type"] == "game_over"
                assert go["winner"] == "alice"
                bob_res = next(r for r in go["results"] if r["username"] == "bob")
                assert bob_res["disqualified"] is True
                assert bob_res["finished"] is False


def test_websocket_reconnect_auth_failures(monkeypatch) -> None:
    monkeypatch.setattr(ws_handlers, "RECONNECT_AUTH_TIMEOUT_SECONDS", 0.1)
    client, rm, _ = _build_test_client()
    with client:
        code = client.post("/api/rooms").json()["code"]
        with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
            assert ws_alice.receive_json()["type"] == "room_state"

            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                state_bob = ws_bob.receive_json()
                bob_token = state_bob["reconnect_token"]
                assert bob_token
                assert ws_alice.receive_json()["type"] == "player_joined"

            # Bob disconnected
            left_msg = ws_alice.receive_json()
            assert left_msg["type"] == "player_left"
            assert left_msg["username"] == "bob"

            # 1. Token passed in URL does not authenticate; wrong first-message token rejected
            with client.websocket_connect(f"/ws/{code}?username=bob&token={bob_token}") as ws_bad:
                ws_bad.send_json({"type": "auth", "token": "wrong-token"})
                err = ws_bad.receive_json()
                assert err["type"] == "error"
                assert err["code"] == "invalid_token"
                with pytest.raises(WebSocketDisconnect) as exc_bad:
                    ws_bad.receive_json()
                assert exc_bad.value.code == 4001

            # 2. Sending non-auth first message is rejected
            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_non_auth:
                ws_non_auth.send_json({"type": "pong"})
                err = ws_non_auth.receive_json()
                assert err["type"] == "error"
                assert err["code"] == "auth_required"
                with pytest.raises(WebSocketDisconnect) as exc_non_auth:
                    ws_non_auth.receive_json()
                assert exc_non_auth.value.code == 4001

            # 3. Failing to authenticate within timeout closes the socket
            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_timeout:
                err = ws_timeout.receive_json()
                assert err["type"] == "error"
                assert err["code"] == "auth_required"
                with pytest.raises(WebSocketDisconnect) as exc_to:
                    ws_timeout.receive_json()
                assert exc_to.value.code == 4001

            assert rm.rooms[code].players["bob"].connected is False

            # 4. Valid first-message auth succeeds
            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_ok:
                ws_ok.send_json({"type": "auth", "token": bob_token})
                re_state = ws_ok.receive_json()
                assert re_state["type"] == "room_state"
                assert re_state["you"] == "bob"
                assert re_state["reconnect_token"] is None
                re_notice = ws_alice.receive_json()
                assert re_notice["type"] == "player_reconnected"
                assert re_notice["username"] == "bob"


def test_websocket_back_move_and_reconnect() -> None:
    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = MockWikiClient()
    wiki.add_article("Alpha", ["Beta", "Gamma"])
    wiki.add_article("Beta", ["Delta", "Gamma", "Alpha"])
    wiki.add_article("Delta", [])
    wiki.add_article("Gamma", ["Alpha"])
    app = create_app(room_manager=rm, wiki_client=wiki)
    client = TestClient(app)

    with client:
        code = client.post("/api/rooms").json()["code"]
        with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
            rs_alice = ws_alice.receive_json()
            alice_token = rs_alice["reconnect_token"]
            assert rs_alice["can_go_back"] is False

            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                assert ws_bob.receive_json()["type"] == "room_state"
                assert ws_alice.receive_json()["type"] == "player_joined"

                ws_alice.send_json({"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"})
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"
                ws_alice.send_json({"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"})
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"

                ws_alice.send_json({"type": "start_game"})
                assert ws_alice.receive_json()["type"] == "countdown_started"
                assert ws_bob.receive_json()["type"] == "countdown_started"
                assert ws_alice.receive_json()["type"] == "game_started"
                assert ws_bob.receive_json()["type"] == "game_started"

                # Back at start is rejected
                ws_alice.send_json({"type": "back"})
                err_start = ws_alice.receive_json()
                assert err_start["type"] == "error"
                assert err_start["code"] == "invalid_move"

                # Alpha -> Beta -> Delta (Dead-end)
                ws_alice.send_json({"type": "move", "title": "Beta"})
                ma1 = ws_alice.receive_json()
                assert ma1["type"] == "move_accepted"
                assert ma1["can_go_back"] is True
                assert ws_alice.receive_json()["type"] == "player_progress"
                assert ws_bob.receive_json()["type"] == "player_progress"

                ws_alice.send_json({"type": "move", "title": "Delta"})
                ma2 = ws_alice.receive_json()
                assert ma2["type"] == "move_accepted"
                assert ma2["clicks"] == 2
                assert ma2["can_go_back"] is True
                assert ws_alice.receive_json()["type"] == "player_progress"
                assert ws_bob.receive_json()["type"] == "player_progress"

                # Back from Delta -> Beta counts 1 click and restores Beta article/links
                ws_alice.send_json({"type": "back"})
                mb1 = ws_alice.receive_json()
                assert mb1["type"] == "move_accepted"
                assert mb1["step"]["title"] == "Beta"
                assert mb1["article"]["title"] == "Beta"
                assert mb1["clicks"] == 3
                assert mb1["can_go_back"] is True
                prog_a = ws_alice.receive_json()
                prog_b = ws_bob.receive_json()
                assert prog_a["type"] == "player_progress"
                assert prog_a["clicks"] == 3
                assert prog_b["clicks"] == 3

                # Disconnect and reconnect Alice: current_article is Beta and can_go_back is True
                ws_alice.close()
                left = ws_bob.receive_json()
                assert left["type"] == "player_left"
                assert left["username"] == "alice"

                with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice_re:
                    ws_alice_re.send_json({"type": "auth", "token": alice_token})
                    re_state = ws_alice_re.receive_json()
                    assert re_state["type"] == "room_state"
                    assert re_state["current_article"]["title"] == "Beta"
                    assert re_state["can_go_back"] is True
                    assert ws_bob.receive_json()["type"] == "player_reconnected"

                    # Back from Beta -> Alpha sets can_go_back=False
                    ws_alice_re.send_json({"type": "back"})
                    mb2 = ws_alice_re.receive_json()
                    assert mb2["type"] == "move_accepted"
                    assert mb2["article"]["title"] == "Alpha"
                    assert mb2["clicks"] == 4
                    assert mb2["can_go_back"] is False
                    assert ws_alice_re.receive_json()["type"] == "player_progress"
                    assert ws_bob.receive_json()["type"] == "player_progress"

                    # Win from Alpha -> Gamma: full route includes back steps
                    ws_alice_re.send_json({"type": "move", "title": "Gamma"})
                    assert ws_alice_re.receive_json()["type"] == "move_accepted"
                    assert ws_alice_re.receive_json()["type"] == "player_progress"
                    assert ws_bob.receive_json()["type"] == "player_progress"
                    go = ws_alice_re.receive_json()
                    assert go["type"] == "game_over"
                    alice_res = next(r for r in go["results"] if r["username"] == "alice")
                    assert alice_res["clicks"] == 5
                    assert [s["title"] for s in alice_res["path"]] == [
                        "Alpha",
                        "Beta",
                        "Delta",
                        "Beta",
                        "Alpha",
                        "Gamma",
                    ]

                    # Back rejected after race finishes
                    ws_alice_re.send_json({"type": "back"})
                    err_fin = ws_alice_re.receive_json()
                    assert err_fin["type"] == "error"
                    assert err_fin["code"] == "wrong_state"


def test_websocket_race_timeout_ends_match_with_no_winner(monkeypatch) -> None:
    monkeypatch.setattr(rooms_mod, "RACE_TIME_LIMIT_SECONDS", 0.15)
    client, rm, _ = _build_test_client()
    with client:
        code = client.post("/api/rooms").json()["code"]
        with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice:
            rs_alice = ws_alice.receive_json()
            assert rs_alice["time_limit_seconds"] == pytest.approx(0.15)

            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                assert ws_bob.receive_json()["type"] == "room_state"
                assert ws_alice.receive_json()["type"] == "player_joined"

                ws_alice.send_json({"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"})
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"
                ws_alice.send_json({"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"})
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"

                ws_alice.send_json({"type": "start_game"})
                assert ws_alice.receive_json()["type"] == "countdown_started"
                assert ws_bob.receive_json()["type"] == "countdown_started"

                gs_alice = ws_alice.receive_json()
                gs_bob = ws_bob.receive_json()
                assert gs_alice["type"] == "game_started"
                assert gs_alice["time_limit_seconds"] == pytest.approx(0.15)
                assert gs_bob["time_limit_seconds"] == pytest.approx(0.15)

                # Wait for automatic timeout broadcast
                go_alice = ws_alice.receive_json()
                go_bob = ws_bob.receive_json()
                assert go_alice["type"] == "game_over"
                assert go_alice["reason"] == "timeout"
                assert go_alice["winner"] is None
                assert all(not r["finished"] for r in go_alice["results"])
                assert go_bob["reason"] == "timeout"
                assert go_bob["winner"] is None

                # Moves rejected after timeout
                ws_alice.send_json({"type": "move", "title": "Gamma"})
                err = ws_alice.receive_json()
                assert err["type"] == "error"
                assert err["code"] == "wrong_state"

                # Play again returns to LOBBY
                ws_alice.send_json({"type": "play_again"})
                assert ws_alice.receive_json()["state"] == "LOBBY"
                assert ws_bob.receive_json()["state"] == "LOBBY"


@pytest.mark.anyio
async def test_http_rate_limits_and_proxy_ip_trust(monkeypatch) -> None:
    monkeypatch.setattr(main_mod, "ROOM_CREATE_RATE_LIMIT", 2)
    monkeypatch.setattr(main_mod, "SEARCH_RATE_LIMIT", 3)
    monkeypatch.setattr(main_mod, "RATE_LIMIT_WINDOW_SECONDS", 60.0)
    monkeypatch.delenv("RENDER", raising=False)

    clock = FakeClock()
    rm = RoomManager(clock=clock)
    wiki = MockWikiClient()
    wiki.add_article("Alpha", ["Beta"])
    wiki.search_map["Alp"] = ["Alpha"]
    app = create_app(room_manager=rm, wiki_client=wiki, rate_limit_clock=clock)

    async with app.router.lifespan_context(app):
        # 1. Local tunnel (127.0.0.1) trusts valid CF-Connecting-IP per client
        tunnel_transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=tunnel_transport, base_url="http://test") as client:
            assert (await client.post("/api/rooms", headers={"CF-Connecting-IP": "203.0.113.10"})).status_code == 201
            assert (await client.post("/api/rooms", headers={"CF-Connecting-IP": "203.0.113.10"})).status_code == 201
            blocked = await client.post("/api/rooms", headers={"CF-Connecting-IP": "203.0.113.10"})
            assert blocked.status_code == 429
            assert int(blocked.headers["Retry-After"]) >= 1

            # Different CF-Connecting-IP through the same local tunnel still succeeds
            assert (await client.post("/api/rooms", headers={"CF-Connecting-IP": "203.0.113.20"})).status_code == 201

            # Invalid CF-Connecting-IP falls back cleanly to 127.0.0.1
            assert (await client.post("/api/rooms", headers={"CF-Connecting-IP": "not-an-ip"})).status_code == 201
            assert (await client.post("/api/rooms", headers={"CF-Connecting-IP": "not-an-ip"})).status_code == 201
            assert (await client.post("/api/rooms", headers={"CF-Connecting-IP": "not-an-ip"})).status_code == 429

        # 2. Direct non-tunnel peer ignores spoofed CF-Connecting-IP and X-Forwarded-For
        direct_transport = httpx.ASGITransport(app=app, client=("198.51.100.5", 50001))
        async with httpx.AsyncClient(transport=direct_transport, base_url="http://test") as client:
            assert (
                await client.post(
                    "/api/rooms",
                    headers={"CF-Connecting-IP": "10.1.1.1", "X-Forwarded-For": "10.2.2.2"},
                )
            ).status_code == 201
            assert (
                await client.post(
                    "/api/rooms",
                    headers={"CF-Connecting-IP": "10.1.1.2", "X-Forwarded-For": "10.2.2.3"},
                )
            ).status_code == 201
            spoof_blocked = await client.post(
                "/api/rooms",
                headers={"CF-Connecting-IP": "10.1.1.3", "X-Forwarded-For": "10.2.2.4"},
            )
            assert spoof_blocked.status_code == 429

        # 3. Render proxy (RENDER=true) resolves leftmost valid X-Forwarded-For and ignores non-tunnel CF-Connecting-IP
        monkeypatch.setenv("RENDER", "true")
        render_transport = httpx.ASGITransport(app=app, client=("10.20.30.40", 50002))
        async with httpx.AsyncClient(transport=render_transport, base_url="http://test") as client:
            assert (
                await client.get(
                    "/api/wiki/search",
                    params={"q": "Alp"},
                    headers={
                        "X-Forwarded-For": "198.51.100.77, 10.20.30.1",
                        "CF-Connecting-IP": "203.0.113.99",
                    },
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/api/wiki/search",
                    params={"q": "Alp"},
                    headers={
                        "X-Forwarded-For": "198.51.100.77, 10.20.30.1",
                        "CF-Connecting-IP": "203.0.113.100",
                    },
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/api/wiki/search",
                    params={"q": "Alp"},
                    headers={"X-Forwarded-For": "198.51.100.77, 10.20.30.1"},
                )
            ).status_code == 200
            search_blocked = await client.get(
                "/api/wiki/search",
                params={"q": "Alp"},
                headers={"X-Forwarded-For": "198.51.100.77, 10.20.30.1"},
            )
            assert search_blocked.status_code == 429
            assert int(search_blocked.headers["Retry-After"]) >= 1

            # Different visitor IP behind Render still allowed
            assert (
                await client.get(
                    "/api/wiki/search",
                    params={"q": "Alp"},
                    headers={"X-Forwarded-For": "198.51.100.88, 10.20.30.1"},
                )
            ).status_code == 200

            # Advancing clock past window resets quota
            clock.advance(61.0)
            assert (
                await client.get(
                    "/api/wiki/search",
                    params={"q": "Alp"},
                    headers={"X-Forwarded-For": "198.51.100.77, 10.20.30.1"},
                )
            ).status_code == 200


def test_websocket_avatar_validation_and_persistence() -> None:
    client, rm, _ = _build_test_client()
    with client:
        code = client.post("/api/rooms").json()["code"]
        # Passing avatar in URL has no effect
        with client.websocket_connect(f"/ws/{code}?username=alice&avatar=evil") as ws_alice:
            rs_alice = ws_alice.receive_json()
            alice_token = rs_alice["reconnect_token"]
            assert rs_alice["players"][0]["avatar"]["head"] == "round"

            # First WS message sets alice's avatar cleanly (omitting new Step C keys defaults them to "none")
            legacy_alice_av = {
                "head": "square",
                "eyes": "bright",
                "eyebrows": "raised",
                "mouth": "cat",
                "hair": "bob",
                "accessory": "round_glasses",
                "face_color": "#4c2b16",
                "bg_color": "#dcfce7",
            }
            alice_av = {
                "head": legacy_alice_av["head"],
                "eyes": legacy_alice_av["eyes"],
                "eyebrows": legacy_alice_av["eyebrows"],
                "nose": "none",
                "mouth": legacy_alice_av["mouth"],
                "hair": legacy_alice_av["hair"],
                "hair_color": "#2a262c",
                "eye_color": "#1b1c1f",
                "facial_hair": "none",
                "face_details": "none",
                "eyewear": "round_glasses",
                "headwear": "none",
                "earrings": "none",
                "line_style": "clean",
                "outline_color": "auto",
                "face_color": legacy_alice_av["face_color"],
                "bg_color": legacy_alice_av["bg_color"],
            }
            ws_alice.send_json({"type": "set_avatar", "avatar": legacy_alice_av})
            av_msg = ws_alice.receive_json()
            assert av_msg["type"] == "avatar_updated"
            assert av_msg["username"] == "alice"
            assert av_msg["avatar"] == alice_av

            with client.websocket_connect(f"/ws/{code}?username=bob") as ws_bob:
                rs_bob = ws_bob.receive_json()
                assert next(p for p in rs_bob["players"] if p["username"] == "alice")["avatar"] == alice_av
                assert ws_alice.receive_json()["type"] == "player_joined"

                # Unknown keys rejected
                ws_bob.send_json({"type": "set_avatar", "avatar": {**alice_av, "extra": "x"}})
                err_extra = ws_bob.receive_json()
                assert err_extra["type"] == "error"
                assert err_extra["code"] == "invalid_message"

                # Disallowed SVG/markup rejected
                ws_bob.send_json({"type": "set_avatar", "avatar": {**alice_av, "hair": "<svg>x</svg>"}})
                err_svg = ws_bob.receive_json()
                assert err_svg["type"] == "error"
                assert err_svg["code"] == "invalid_message"

                # Targeting another user rejected
                ws_bob.send_json({"type": "set_avatar", "username": "alice", "avatar": alice_av})
                err_target = ws_bob.receive_json()
                assert err_target["type"] == "error"
                assert err_target["code"] == "invalid_message"

                # Configure and start race -> avatar locked during COUNTDOWN and RUNNING
                ws_alice.send_json({"type": "update_config", "slot": "start", "mode": "manual", "title": "Alpha"})
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"
                ws_alice.send_json({"type": "update_config", "slot": "end", "mode": "manual", "title": "Gamma"})
                assert ws_alice.receive_json()["type"] == "config_updated"
                assert ws_bob.receive_json()["type"] == "config_updated"
                ws_alice.send_json({"type": "start_game"})
                assert ws_alice.receive_json()["type"] == "countdown_started"
                assert ws_bob.receive_json()["type"] == "countdown_started"

                gs_alice = ws_alice.receive_json()
                gs_bob = ws_bob.receive_json()
                assert next(p for p in gs_alice["players"] if p["username"] == "alice")["avatar"] == alice_av
                assert gs_bob["type"] == "game_started"

                # Avatar locked during RUNNING
                ws_bob.send_json({"type": "set_avatar", "avatar": alice_av})
                err_run = ws_bob.receive_json()
                assert err_run["type"] == "error"
                assert err_run["code"] == "wrong_state"

                # Disconnect and reconnect Alice -> avatar is preserved
                ws_alice.close()
                assert ws_bob.receive_json()["type"] == "player_left"

                with client.websocket_connect(f"/ws/{code}?username=alice") as ws_alice_re:
                    ws_alice_re.send_json({"type": "auth", "token": alice_token})
                    re_state = ws_alice_re.receive_json()
                    assert re_state["type"] == "room_state"
                    assert next(p for p in re_state["players"] if p["username"] == "alice")["avatar"] == alice_av
                    assert ws_bob.receive_json()["type"] == "player_reconnected"

                    # Win race -> results include avatars
                    ws_alice_re.send_json({"type": "move", "title": "Gamma"})
                    assert ws_alice_re.receive_json()["type"] == "move_accepted"
                    assert ws_alice_re.receive_json()["type"] == "player_progress"
                    assert ws_bob.receive_json()["type"] == "player_progress"
                    go = ws_alice_re.receive_json()
                    go_bob = ws_bob.receive_json()
                    assert go["type"] == "game_over"
                    assert go_bob["type"] == "game_over"
                    alice_res = next(r for r in go["results"] if r["username"] == "alice")
                    assert alice_res["avatar"] == alice_av

                    # play_again returns to LOBBY and unlocks avatar editing (bob became host on alice disconnect)
                    ws_bob.send_json({"type": "play_again"})
                    assert ws_alice_re.receive_json()["state"] == "LOBBY"
                    assert ws_bob.receive_json()["state"] == "LOBBY"

                    ws_bob.send_json({
                        "type": "set_avatar",
                        "avatar": {
                            **alice_av,
                            "head": "oval",
                            "facial_hair": "handlebar",
                            "face_details": "sweat",
                            "line_style": "sketchy",
                            "outline_color": "inverted",
                            "bg_color": "doodle_stars",
                        },
                    })
                    upd = ws_bob.receive_json()
                    assert upd["type"] == "avatar_updated"
                    assert upd["username"] == "bob"
                    assert upd["avatar"]["head"] == "oval"
                    assert upd["avatar"]["facial_hair"] == "handlebar"
                    assert upd["avatar"]["face_details"] == "sweat"
                    assert upd["avatar"]["line_style"] == "sketchy"
                    assert upd["avatar"]["outline_color"] == "inverted"
                    assert upd["avatar"]["bg_color"] == "doodle_stars"
                    assert ws_alice_re.receive_json()["type"] == "avatar_updated"








