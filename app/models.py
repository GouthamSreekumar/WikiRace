"""Domain dataclasses, enums, and Pydantic schemas for WikiRace."""

from __future__ import annotations

import asyncio
import json
import time
from collections import deque
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

_AVATAR_OPTIONS_PATH = Path(__file__).resolve().parent.parent / "static" / "avatar_options.json"
_AVATAR_SCHEMA = json.loads(_AVATAR_OPTIONS_PATH.read_text(encoding="utf-8"))
AVATAR_DEFAULTS: dict[str, str] = dict(_AVATAR_SCHEMA["defaults"])
AVATAR_ALLOWLISTS: dict[str, frozenset[str]] = {
    cat["key"]: frozenset(opt["id"] for opt in cat["options"])
    for cat in _AVATAR_SCHEMA["categories"]
}


class AvatarConfig(BaseModel):
    """Validated avatar option IDs constrained strictly by avatar_options.json."""

    model_config = ConfigDict(extra="forbid")

    head: str = AVATAR_DEFAULTS["head"]
    eyes: str = AVATAR_DEFAULTS["eyes"]
    eyebrows: str = AVATAR_DEFAULTS["eyebrows"]
    nose: str = AVATAR_DEFAULTS["nose"]
    mouth: str = AVATAR_DEFAULTS["mouth"]
    hair: str = AVATAR_DEFAULTS["hair"]
    hair_color: str = AVATAR_DEFAULTS["hair_color"]
    eye_color: str = AVATAR_DEFAULTS["eye_color"]
    facial_hair: str = AVATAR_DEFAULTS["facial_hair"]
    face_details: str = AVATAR_DEFAULTS["face_details"]
    eyewear: str = AVATAR_DEFAULTS["eyewear"]
    headwear: str = AVATAR_DEFAULTS["headwear"]
    earrings: str = AVATAR_DEFAULTS["earrings"]
    line_style: str = AVATAR_DEFAULTS["line_style"]
    outline_color: str = AVATAR_DEFAULTS["outline_color"]
    face_color: str = AVATAR_DEFAULTS["face_color"]
    bg_color: str = AVATAR_DEFAULTS["bg_color"]

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_accessory(cls, data: object) -> object:
        """Accept legacy 'accessory' payloads by mapping into eyewear/headwear/earrings/face_details."""
        if not isinstance(data, dict) or "accessory" not in data:
            return data
        copied = dict(data)
        acc = copied.pop("accessory")
        legacy_map: dict[str, tuple[str, str] | None] = {
            "none": None,
            "round_glasses": ("eyewear", "round_glasses"),
            "sunglasses": ("eyewear", "sunglasses"),
            "headband": ("headwear", "headband"),
            "cap": ("headwear", "cap"),
            "blush": ("face_details", "blush"),
            "earrings": ("earrings", "hoops"),
        }
        if not isinstance(acc, str) or acc not in legacy_map:
            raise ValueError(f"Invalid avatar accessory: {acc!r}")
        mapped = legacy_map[acc]
        if mapped is not None:
            field_name, field_val = mapped
            if field_name not in copied or copied[field_name] == AVATAR_DEFAULTS[field_name]:
                copied[field_name] = field_val
        return copied

    @model_validator(mode="after")
    def validate_allowlist(self) -> AvatarConfig:
        for key, allowed in AVATAR_ALLOWLISTS.items():
            val = getattr(self, key)
            if not isinstance(val, str) or val not in allowed:
                raise ValueError(f"Invalid avatar {key}: {val!r}")
        return self


def default_avatar() -> AvatarConfig:
    """Return a default AvatarConfig validated against the shared option list."""
    return AvatarConfig(**AVATAR_DEFAULTS)


class RoomState(str, Enum):
    """Lifecycle states for a WikiRace room."""

    LOBBY = "LOBBY"
    COUNTDOWN = "COUNTDOWN"
    RUNNING = "RUNNING"
    FINISHED = "FINISHED"


class ArticleMode(str, Enum):
    """Selection mode for start/end Wikipedia articles."""

    MANUAL = "manual"
    RANDOM = "random"


class ArticleSlot(str, Enum):
    """Target slot for lobby configuration."""

    START = "start"
    END = "end"


class FinishReason(str, Enum):
    """Reason a race transitioned to FINISHED."""

    WINNER = "winner"
    ABANDONED = "abandoned"
    TIMEOUT = "timeout"


class ErrorCode(str, Enum):
    """Pinned WebSocket and API error codes."""

    ROOM_NOT_FOUND = "room_not_found"
    ROOM_FULL = "room_full"
    DUPLICATE_USERNAME = "duplicate_username"
    INVALID_USERNAME = "invalid_username"
    GAME_IN_PROGRESS = "game_in_progress"
    NOT_HOST = "not_host"
    WRONG_STATE = "wrong_state"
    INVALID_CONFIG = "invalid_config"
    INVALID_NAMESPACE = "invalid_namespace"
    INVALID_MOVE = "invalid_move"
    WIKI_ERROR = "wiki_error"
    INVALID_MESSAGE = "invalid_message"
    AUTH_REQUIRED = "auth_required"
    INVALID_TOKEN = "invalid_token"
    RATE_LIMITED = "rate_limited"


@dataclass(slots=True)
class PathStep:
    """A single visited article step in a player's race path."""

    title: str
    elapsed_ms: int
    timestamp: float


@dataclass(slots=True)
class ArticleConfig:
    """Configured start or end article in a room."""

    title: str
    mode: ArticleMode
    description: str | None = None
    extract: str | None = None
    thumbnail_url: str | None = None


@dataclass(slots=True)
class Player:
    """In-memory player state within a room."""

    username: str
    path: list[PathStep] = field(default_factory=list)
    nav_stack: list[str] = field(default_factory=list)
    clicks: int = 0
    finished: bool = False
    connected: bool = True
    disconnected_at: float | None = None
    permanently_removed: bool = False
    quit: bool = False
    disqualified: bool = False
    tab_hidden_at: float | None = None
    tab_dq_task: asyncio.Task[None] | None = field(default=None, repr=False)
    reconnect_token: str = ""
    avatar: AvatarConfig = field(default_factory=default_avatar)
    avatar_change_timestamps: deque[float] = field(default_factory=deque, repr=False)
    in_flight_prefetches: int = 0


@dataclass
class Room:
    """In-memory state for a single WikiRace room."""

    code: str
    host: str
    players: dict[str, Player] = field(default_factory=dict)
    state: RoomState = RoomState.LOBBY
    start: ArticleConfig | None = None
    end: ArticleConfig | None = None
    disqualify_on_tab_switch: bool = False
    started_at: float | None = None
    countdown_start_at: float | None = None
    finished_at: float | None = None
    finish_reason: FinishReason | None = None
    winner: str | None = None
    created_at: float = field(default_factory=time.time)
    empty_since: float | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    countdown_task: asyncio.Task[None] | None = None
    timeout_task: asyncio.Task[None] | None = None
    prefetch_timestamps: deque[float] = field(default_factory=deque)


# ---------------------------------------------------------------------------
# HTTP & Shared Payloads
# ---------------------------------------------------------------------------


class CreateRoomResponse(BaseModel):
    """Response returned when creating a new room."""

    code: str


class RoomExistsResponse(BaseModel):
    """Lightweight room existence and status check response."""

    code: str
    state: RoomState
    player_count: int
    max_players: int


class WikiSearchResponse(BaseModel):
    """Response returned from the Wikipedia opensearch proxy."""

    query: str
    results: list[str]


class ArticleSummary(BaseModel):
    """Configured article summary shared in lobby/room state."""

    title: str
    mode: ArticleMode
    description: str | None = None
    extract: str | None = None
    thumbnail_url: str | None = None


class ArticlePayload(BaseModel):
    """Sanitized Wikipedia article sent to a racing client."""

    title: str
    html: str
    stylesheets: list[str] = Field(default_factory=list)


class PathStepPayload(BaseModel):
    """Serializable step in a player's path."""

    title: str
    elapsed_ms: int
    timestamp: float


class PlayerPublicPayload(BaseModel):
    """Public player status (never reveals route during a live race)."""

    username: str
    clicks: int
    finished: bool
    connected: bool
    quit: bool = False
    disqualified: bool = False
    avatar: AvatarConfig = Field(default_factory=default_avatar)


class PlayerResultPayload(BaseModel):
    """End-of-race player breakdown including full path."""

    username: str
    clicks: int
    finished: bool
    quit: bool = False
    disqualified: bool = False
    avatar: AvatarConfig = Field(default_factory=default_avatar)
    elapsed_ms: int | None
    path: list[PathStepPayload]


class GameOverPayload(BaseModel):
    """Result summary embedded in room_state when FINISHED."""

    reason: FinishReason
    winner: str | None
    elapsed_ms: int | None
    end_title: str | None
    results: list[PlayerResultPayload]


# ---------------------------------------------------------------------------
# Client -> Server WebSocket Messages
# ---------------------------------------------------------------------------


class AuthMessage(BaseModel):
    """Client authentication message carrying a reconnect token."""

    type: Literal["auth"]
    token: str = Field(min_length=1, max_length=256)


class PongMessage(BaseModel):
    """Client heartbeat response."""

    type: Literal["pong"]


class UpdateConfigMessage(BaseModel):
    """Host message to set start or end article mode/title."""

    type: Literal["update_config"]
    slot: ArticleSlot
    mode: ArticleMode
    title: str | None = None


class RerollArticleMessage(BaseModel):
    """Host message to roll a new random article for start or end."""

    type: Literal["reroll_article"]
    slot: ArticleSlot


class StartGameMessage(BaseModel):
    """Host message to begin countdown and race."""

    type: Literal["start_game"]


class MoveMessage(BaseModel):
    """Player message indicating a clicked article link."""

    type: Literal["move"]
    title: str = Field(min_length=1, max_length=300)


class BackMessage(BaseModel):
    """Player message requesting to step back to the previous article."""

    type: Literal["back"]


class PlayAgainMessage(BaseModel):
    """Host message to return all players to the lobby."""

    type: Literal["play_again"]


class LeaveRoomMessage(BaseModel):
    """Player message to permanently leave the current room."""

    type: Literal["leave_room"]


class PrefetchMessage(BaseModel):
    """Client hint to warm-cache a hovered/touched article link."""

    type: Literal["prefetch"]
    title: str = Field(min_length=1, max_length=300)


class SetTabRuleMessage(BaseModel):
    """Host toggle for disqualifying players who switch tabs during a race."""

    type: Literal["set_tab_rule"]
    enabled: bool


class TabSwitchedMessage(BaseModel):
    """Client report when the user leaves/switches away from the race tab."""

    type: Literal["tab_switched"]


class TabHiddenMessage(BaseModel):
    """Client report when the race tab becomes hidden."""

    type: Literal["tab_hidden"]


class TabVisibleMessage(BaseModel):
    """Client report when the race tab becomes visible again."""

    type: Literal["tab_visible"]


class SetAvatarMessage(BaseModel):
    """Player message updating their own avatar option IDs in LOBBY."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["set_avatar"]
    avatar: AvatarConfig


ClientMessage = Annotated[
    Union[
        AuthMessage,
        PongMessage,
        UpdateConfigMessage,
        RerollArticleMessage,
        StartGameMessage,
        MoveMessage,
        BackMessage,
        PlayAgainMessage,
        LeaveRoomMessage,
        PrefetchMessage,
        SetTabRuleMessage,
        TabSwitchedMessage,
        TabHiddenMessage,
        TabVisibleMessage,
        SetAvatarMessage,
    ],
    Field(discriminator="type"),
]


# ---------------------------------------------------------------------------
# Server -> Client WebSocket Messages
# ---------------------------------------------------------------------------


class PingMessage(BaseModel):
    """Server heartbeat ping."""

    type: Literal["ping"] = "ping"


class RoomStateMessage(BaseModel):
    """Full snapshot sent to a joining/reconnecting client or on play_again."""

    type: Literal["room_state"] = "room_state"
    code: str
    state: RoomState
    host: str
    you: str
    reconnect_token: str | None = None
    start: ArticleSummary | None
    end: ArticleSummary | None
    disqualify_on_tab_switch: bool = False
    started_at: float | None
    countdown_start_at: float | None
    server_now: float
    time_limit_seconds: float | None = None
    players: list[PlayerPublicPayload]
    your_path: list[PathStepPayload]
    can_go_back: bool = False
    current_article: ArticlePayload | None
    results: GameOverPayload | None = None


class ConfigUpdatedMessage(BaseModel):
    """Broadcast when start or end configuration changes in LOBBY."""

    type: Literal["config_updated"] = "config_updated"
    start: ArticleSummary | None
    end: ArticleSummary | None
    disqualify_on_tab_switch: bool = False


class PlayerEventMessage(BaseModel):
    """Broadcast when a player joins, reconnects, or leaves."""

    type: Literal["player_joined", "player_reconnected", "player_left"]
    username: str
    host: str
    players: list[PlayerPublicPayload]
    permanent: bool = False
    reason: Literal["quit", "timeout"] | None = None


class CountdownStartedMessage(BaseModel):
    """Broadcast once when host starts the match; client counts down to start_at."""

    type: Literal["countdown_started"] = "countdown_started"
    start_at: float
    server_now: float


class GameStartedMessage(BaseModel):
    """Sent to each player when the race becomes active."""

    type: Literal["game_started"] = "game_started"
    started_at: float
    start_title: str
    end_title: str
    end_summary: ArticleSummary | None = None
    disqualify_on_tab_switch: bool = False
    time_limit_seconds: float | None = None
    article: ArticlePayload
    your_path: list[PathStepPayload]
    players: list[PlayerPublicPayload]


class PlayerDisqualifiedMessage(BaseModel):
    """Broadcast when a player is disqualified for switching tabs."""

    type: Literal["player_disqualified"] = "player_disqualified"
    username: str
    players: list[PlayerPublicPayload]


class AvatarUpdatedMessage(BaseModel):
    """Broadcast when a player changes their avatar in the lobby."""

    type: Literal["avatar_updated"] = "avatar_updated"
    username: str
    avatar: AvatarConfig
    players: list[PlayerPublicPayload]


class MoveAcceptedMessage(BaseModel):
    """Sent only to the player whose move or back navigation succeeded."""

    type: Literal["move_accepted"] = "move_accepted"
    step: PathStepPayload
    clicks: int
    can_go_back: bool = False
    article: ArticlePayload


class PlayerProgressMessage(BaseModel):
    """Broadcast to room when a player advances (omits path/current title)."""

    type: Literal["player_progress"] = "player_progress"
    username: str
    clicks: int
    players: list[PlayerPublicPayload]


class GameOverMessage(BaseModel):
    """Broadcast when a winner reaches the target or all players abandon."""

    type: Literal["game_over"] = "game_over"
    reason: FinishReason
    winner: str | None
    elapsed_ms: int | None
    end_title: str | None
    results: list[PlayerResultPayload]


class ErrorMessage(BaseModel):
    """Targeted error message sent to a single client."""

    type: Literal["error"] = "error"
    code: ErrorCode
    message: str
