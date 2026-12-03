import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field

from .constants import (
    MAX_PLAYERS,
    MIN_PLAYERS,
    T_LOBBY_ANNOUNCE_INTERVAL,
    T_LOBBY_QUIET,
    T_LOBBY_STALE,
    T_LOBBY_TIMEOUT,
)


def derive_session_id_bytes(room_code: str) -> bytes:
    """128-bit raw bytes = SHA256(room_code)[:16]."""
    return hashlib.sha256(room_code.encode("utf-8")).digest()[:16]


def derive_lobby_id_hex(room_code: str) -> str:
    """128-bit lowercase hex for display/logging."""
    return derive_session_id_bytes(room_code).hex()


def compute_participants_hash(participants: list[str]) -> str:
    """SHA256 hex of canonical sorted participants list."""
    canonical = json.dumps(sorted(participants), separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

@dataclass
class LobbyEntry:
    lobby_peer_id: str
    display_name: str
    host: str
    port: int
    last_seen: float


@dataclass
class SessionManifest:
    session_id: bytes
    peers_by_id: dict[int, dict]
    id_by_lobby_id: dict[str, int]
    my_peer_id: int


@dataclass
class LobbyManager:
    room_code: str
    display_name: str
    host: str
    game_port: int
    lobby_peer_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    session_id: bytes = b""
    roster: dict[str, LobbyEntry] = field(default_factory=dict)
    started_at: float = 0.0
    last_roster_change: float = 0.0
    last_announce_at: float = 0.0
    last_vote_at: float = 0.0
    active_vote_participants: list[str] | None = None
    vote_acks: set[str] = field(default_factory=set)
    forced_vote_used: bool = False
    closed: bool = False
    manifest: SessionManifest | None = None

    forced_vote_at: float | None = None

    def __post_init__(self) -> None:
        self.session_id = derive_session_id_bytes(self.room_code)
        now = time.monotonic()
        if not self.started_at:
            self.started_at = now
        if not self.last_roster_change:
            self.last_roster_change = now
        self.roster[self.lobby_peer_id] = LobbyEntry(
            lobby_peer_id=self.lobby_peer_id,
            display_name=self.display_name,
            host=self.host,
            port=self.game_port,
            last_seen=now,
        )

    def sorted_lobby_ids(self) -> list[str]:
        return sorted(self.roster.keys())

    def handle_presence(self, payload: dict, now: float | None = None) -> None:
        if self.closed:
            return
        now = time.monotonic() if now is None else now
        pid = payload.get("lobby_peer_id")
        if not pid:
            return
        prev_keys = set(self.roster.keys())

        if pid not in self.roster and len(self.roster) >= MAX_PLAYERS:
            return

        self.roster[pid] = LobbyEntry(
            lobby_peer_id=pid,
            display_name=payload.get("display_name", f"Peer-{pid[:6]}"),
            host=payload["host"],
            port=int(payload["port"]),
            last_seen=now,
        )
        if set(self.roster.keys()) != prev_keys:
            self.last_roster_change = now
            self._reset_vote()

    def handle_leave(self, payload: dict, now: float | None = None) -> None:
        if self.closed:
            return
        now = time.monotonic() if now is None else now
        pid = payload.get("lobby_peer_id")
        if pid in self.roster and pid != self.lobby_peer_id:
            del self.roster[pid]
            self.last_roster_change = now
            self._reset_vote()

    def _reset_vote(self) -> None:
        self.active_vote_participants = None
        self.vote_acks.clear()

    def handle_start_vote(self, payload: dict) -> dict | None:
        """Return the LOBBY_START_ACK payload to broadcast, or None if our roster disagrees."""
        proposed = sorted(payload.get("participants", []))
        ack = {"participants_hash": compute_participants_hash(proposed),
               "lobby_peer_id": self.lobby_peer_id}   # extra field (allowed by §8.3) naming the sender
        if self.closed:
            # Already closed: keep re-ACKing the same list so peers that missed an ACK can close.
            if self.manifest and proposed == sorted(self.manifest.id_by_lobby_id):
                return ack
            return None
        if proposed != self.sorted_lobby_ids():
            return None
        if self.active_vote_participants != proposed:
            # Start tracking this vote even if we did not propose it ourselves.
            self.active_vote_participants = proposed
            self.vote_acks = {self.lobby_peer_id}
        return ack

    def handle_start_ack(self, payload: dict) -> bool:
        """return true if the vote is now complete and the manifest is built, false otherwise."""
        if self.closed or not self.active_vote_participants:
            return False
        expected_hash = compute_participants_hash(self.active_vote_participants)
        if payload.get("participants_hash") != expected_hash:
            return False

        # Count each participant once, by the lobby_peer_id the ACK names. An ACK that
        # doesn't name its sender can't be attributed, so it isn't counted.
        sender = payload.get("lobby_peer_id")
        if sender in self.active_vote_participants:
            self.vote_acks.add(sender)

        if set(self.active_vote_participants).issubset(self.vote_acks):
            self._build_manifest(self.active_vote_participants)
            self.closed = True
            return True
        return False

    def _build_manifest(self, agreed_lobby_ids: list[str]) -> None:
        ordered = sorted(agreed_lobby_ids)
        peers_by_id: dict[int, dict] = {}
        id_by_lobby_id: dict[str, int] = {}
        for idx, lpid in enumerate(ordered, start=1):
            entry = self.roster[lpid]
            peers_by_id[idx] = {
                "peer_id": idx,
                "lobby_peer_id": lpid,
                "display_name": entry.display_name,
                "host": entry.host,
                "port": entry.port,
            }
            id_by_lobby_id[lpid] = idx

        self.manifest = SessionManifest(
            session_id=self.session_id,
            peers_by_id=peers_by_id,
            id_by_lobby_id=id_by_lobby_id,
            my_peer_id=id_by_lobby_id[self.lobby_peer_id],
        )

    def tick(self, now: float | None = None) -> list[tuple[str, dict]]:
        """Return a list of actions to perform based on the current lobby state and timing."""
        now = time.monotonic() if now is None else now
        actions: list[tuple[str, dict]] = []
        if self.closed:
            return actions

        # 1) Purge stale entries from the roster
        stale_ids = [
            pid
            for pid, entry in self.roster.items()
            if pid != self.lobby_peer_id and (now - entry.last_seen) > T_LOBBY_STALE
        ]
        if stale_ids:
            for pid in stale_ids:
                del self.roster[pid]
            self.last_roster_change = now
            self._reset_vote()

        # 2) Broadcast presence at regular intervals
        if (now - self.last_announce_at) >= T_LOBBY_ANNOUNCE_INTERVAL:
            self.last_announce_at = now
            actions.append((
                "BROADCAST_PRESENCE",
                {
                    "lobby_peer_id": self.lobby_peer_id,
                    "display_name": self.display_name,
                    "host": self.host,
                    "port": self.game_port,
                },
            ))

        current_ids = self.sorted_lobby_ids()
        count = len(current_ids)

        # 3) Timeout if the lobby has been open too long without reaching quorum
        if (now - self.started_at) >= T_LOBBY_TIMEOUT:
            if count >= MIN_PLAYERS and not self.forced_vote_used:
                self.forced_vote_used = True
                self.forced_vote_at = now
                self.active_vote_participants = current_ids
                self.vote_acks = {self.lobby_peer_id}
                self.last_vote_at = now
                actions.append(("BROADCAST_VOTE", {"participants": current_ids}))
                return actions
            if self.forced_vote_at is not None and (now - self.forced_vote_at) < T_LOBBY_QUIET:
                return actions        # the forced vote's one round is still collecting ACKs
            actions.append(("BROADCAST_LEAVE", {"lobby_peer_id": self.lobby_peer_id}))
            actions.append(("LEAVE_TO_IDLE", {}))
            return actions

        # 4) If we have enough players and the lobby has been quiet for a while, initiate or re-broadcast a vote
        quiet_elapsed = (now - self.last_roster_change) >= T_LOBBY_QUIET
        if MIN_PLAYERS <= count <= MAX_PLAYERS and quiet_elapsed:
            if self.active_vote_participants is None:
                self.active_vote_participants = current_ids
                self.vote_acks = {self.lobby_peer_id}
                self.last_vote_at = now
                actions.append(("BROADCAST_VOTE", {"participants": current_ids}))
            elif (now - self.last_vote_at) >= T_LOBBY_QUIET:
                self.last_vote_at = now
                actions.append(("BROADCAST_VOTE", {"participants": self.active_vote_participants}))

        return actions