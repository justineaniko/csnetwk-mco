import threading
import time
import os 
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from member1_network.packet import pack_packet
from .ceremony import RandomnessCeremony
from .constants import (
    LOBBY_PORT,
    LOBBY_SENTINEL_PEER_ID,
    MIN_PLAYERS,
    T_JOIN_TIMEOUT,
    T_SEED_TIMEOUT,
    DisconnectReason,
    ErrorCode,
    MsgType,
    PeerState,
)
from .lobby import LobbyManager
from .state_machine import PeerStateMachine


class SessionSetupManager:
    """Manage the session setup process, including lobby discovery, peer discovery, and randomness ceremony"""

    def __init__(
        self,
        lobby_udp,
        game_udp,
        reliable_layer,
        room_code: str,
        display_name: str,
        host: str,
        decks_by_age: dict[int, list[str]],
        use_both_sides: bool = False,
        verbose: bool = True,
    ) -> None:
        self.lobby_udp = lobby_udp
        self.game_udp = game_udp
        self.reliable = reliable_layer
        self.decks_by_age = decks_by_age
        self.use_both_sides = use_both_sides
        self.verbose = verbose

        self.lock = threading.Lock()
        self.sm = PeerStateMachine(PeerState.IDLE)
        self.lobby = LobbyManager(
            room_code=room_code,
            display_name=display_name,
            host=host,
            game_port=game_udp.port,
        )

        self.hello_acked_peers: set[int] = set()
        self.hello_started_at: float | None = None
        self.ceremony: RandomnessCeremony | None = None
        self.ring_confirmed_peers: set[int] = set()
        self.sent_seed_commit = False
        self.sent_seed_reveal = False
        self.sent_ring_confirm = False
        self._early_commits: list[tuple[int, str]] = []        # SEED_COMMITs received while DISCOVERING
        self._early_rings: list[tuple[int, dict]] = []         # RING_CONFIRMs received before our ring was derived
        self._stop_event = threading.Event()
        self._tick_thread: threading.Thread | None = None

    def _log(self, msg: str) -> None:
        if self.verbose:
            print(f"[SESSION] {msg}")

    def register_handlers(self) -> None:
        """Register message handlers for lobby and reliable layers"""
        self.lobby_udp.register(MsgType.LOBBY_PRESENCE, self._on_lobby_presence)
        self.lobby_udp.register(MsgType.LOBBY_LEAVE, self._on_lobby_leave)
        self.lobby_udp.register(MsgType.LOBBY_START_VOTE, self._on_lobby_start_vote)
        self.lobby_udp.register(MsgType.LOBBY_START_ACK, self._on_lobby_start_ack)

        self.reliable.register(MsgType.HELLO, self._on_hello)
        self.reliable.register(MsgType.HELLO_ACK, self._on_hello_ack)
        self.reliable.register(MsgType.SEED_COMMIT, self._on_seed_commit)
        self.reliable.register(MsgType.SEED_REVEAL, self._on_seed_reveal)
        self.reliable.register(MsgType.RING_CONFIRM, self._on_ring_confirm)

    def start_seeking(self, run_background_tick: bool = True, tick_interval: float = 0.05) -> None:
        """Start the session setup process by entering the LOBBY_SEARCHING state and optionally starting a background tick thread"""
        with self.lock:
            if self.sm.transition(PeerState.LOBBY_SEARCHING):
                now = time.monotonic()
                self.lobby.started_at = now
                self.lobby.last_roster_change = now
                self._log(f"LOBBY_SEARCHING started for room '{self.lobby.room_code}' (id={self.lobby.session_id.hex()})")

        if run_background_tick and self._tick_thread is None:
            def loop() -> None:
                while not self._stop_event.is_set():
                    self.tick()
                    time.sleep(tick_interval)

            self._tick_thread = threading.Thread(target=loop, daemon=True)
            self._tick_thread.start()

    def stop(self) -> None:
        self._stop_event.set()

    def _send_lobby_msg(self, msg_type: MsgType, payload: dict) -> None:
        raw = pack_packet(
            int(msg_type),
            0,
            self.lobby.session_id,
            LOBBY_SENTINEL_PEER_ID,
            0,
            0,
            payload,
        )
        self.lobby_udp.send_broadcast(raw, port=LOBBY_PORT)

    def _on_lobby_presence(self, pkt: dict, addr: tuple) -> None:
        if pkt["session_id"] != self.lobby.session_id:
            return
        with self.lock:
            if self.sm.state == PeerState.LOBBY_SEARCHING:
                self.lobby.handle_presence(pkt["payload"], now=time.monotonic())

    def _on_lobby_leave(self, pkt: dict, addr: tuple) -> None:
        if pkt["session_id"] != self.lobby.session_id:
            return
        with self.lock:
            if self.sm.state == PeerState.LOBBY_SEARCHING:
                self.lobby.handle_leave(pkt["payload"], now=time.monotonic())

    def _on_lobby_start_vote(self, pkt: dict, addr: tuple) -> None:
        if pkt["session_id"] != self.lobby.session_id:
            return
        ack_payload: dict | None = None
        with self.lock:
            if self.sm.state == PeerState.LOBBY_SEARCHING or self.lobby.closed:
                ack_payload = self.lobby.handle_start_vote(pkt["payload"])
        if ack_payload is not None:
            self._send_lobby_msg(MsgType.LOBBY_START_ACK, ack_payload)

    def _on_lobby_start_ack(self, pkt: dict, addr: tuple) -> None:
        if pkt["session_id"] != self.lobby.session_id:
            return
        to_send_hellos: list[int] = []
        with self.lock:
            if self.sm.state == PeerState.LOBBY_SEARCHING:
                if self.lobby.handle_start_ack(pkt["payload"]):
                    to_send_hellos = self._enter_init_and_discover_locked(time.monotonic())

        for pid in to_send_hellos:
            self.reliable.send_reliable(pid, int(MsgType.HELLO), {})

    def _enter_init_and_discover_locked(self, now: float) -> list[int]:
        """Transition from LOBBY_SEARCHING to INIT and then to DISCOVERING, preparing for peer discovery and randomness ceremony"""
        manifest = self.lobby.manifest
        assert manifest is not None

        self.reliable.my_id = manifest.my_peer_id
        self.reliable.session_id = manifest.session_id
        for pid, info in manifest.peers_by_id.items():
            if pid != manifest.my_peer_id:
                self.reliable.add_peer(pid, (info["host"], int(info["port"])))

        self.sm.transition(PeerState.INIT)
        self.sm.transition(PeerState.DISCOVERING)
        self.hello_started_at = now
        self.hello_acked_peers = {manifest.my_peer_id}
        self._log(f"Manifest ready: my_peer_id={manifest.my_peer_id}, peers={sorted(manifest.peers_by_id.keys())}")

        return [pid for pid in manifest.peers_by_id if pid != manifest.my_peer_id]

    def _on_hello(self, pkt: dict, addr: tuple) -> None:
        sender = pkt["sender_id"]
        with self.lock:
            if self.sm.state not in {PeerState.DISCOVERING, PeerState.SEEDING, PeerState.DEALT}:
                return
        self.reliable.send_reliable(sender, int(MsgType.HELLO_ACK), {})

    def _on_hello_ack(self, pkt: dict, addr: tuple) -> None:
        sender = pkt["sender_id"]
        with self.lock:
            if self.sm.state != PeerState.DISCOVERING:
                return
            self.hello_acked_peers.add(sender)
            self._evaluate_hello_barrier_locked(time.monotonic())

    def _evaluate_hello_barrier_locked(self, now: float) -> None:
        """Check if all expected peers have acknowledged the HELLO message or if the join timeout has been reached, and transition to SEEDING if conditions are met"""
        manifest = self.lobby.manifest
        if manifest is None:
            return
        expected = set(manifest.peers_by_id.keys())
        timed_out = self.hello_started_at is not None and (now - self.hello_started_at) >= T_JOIN_TIMEOUT
        if not (expected.issubset(self.hello_acked_peers) or timed_out):
            return

        live_peers = sorted(self.hello_acked_peers)
        if len(live_peers) < MIN_PLAYERS:
            self.sm.abort(DisconnectReason.QUORUM_LOST.value)
            self._log("Session aborted: fewer than MIN_PLAYERS after HELLO barrier")
            return

        self.sm.transition(PeerState.SEEDING)
        self.ceremony = RandomnessCeremony(
            my_peer_id=manifest.my_peer_id,
            live_peer_ids=live_peers,
            use_both_sides=self.use_both_sides,
            started_at=now,
        )
        self._log(f"Entering SEEDING with live peers: {live_peers}")
        for pid, commitment in self._early_commits:
            self.ceremony.record_commit(pid, commitment)
        self._early_commits.clear()

    def _on_seed_commit(self, pkt: dict, addr: tuple) -> None:
        sender = pkt["sender_id"]
        commitment = pkt["payload"].get("commitment", "")
        with self.lock:
            if self.sm.state == PeerState.SEEDING and self.ceremony:
                self.ceremony.record_commit(sender, commitment)
            elif self.sm.state == PeerState.DISCOVERING:
                # The sender finished its HELLO round first; keep this until we enter SEEDING.
                self._early_commits.append((sender, commitment))

    def _on_seed_reveal(self, pkt: dict, addr: tuple) -> None:
        """Handle a SEED_REVEAL message from a peer, verifying the reveal against the previously received commitment and aborting if there is a mismatch"""
        sender = pkt["sender_id"]
        nonce = pkt["payload"].get("nonce", "")
        violation_detail: str | None = None
        with self.lock:
            if self.sm.state == PeerState.SEEDING and self.ceremony:
                ok, reason = self.ceremony.record_and_verify_reveal(sender, nonce)
                if not ok:
                    violation_detail = reason or "SEED_REVEAL commitment mismatch"
                    self.ceremony.drop_peers([sender])
                    if len(self.ceremony.live_peer_ids) < MIN_PLAYERS:
                        self.sm.abort(DisconnectReason.PROTOCOL_VIOLATION.value)

        if violation_detail:
            for pid in self._other_live_peers():
                self.reliable.send_reliable(
                    pid,
                    int(MsgType.ERROR),
                    {
                        "code": ErrorCode.COMMITMENT_MISMATCH.value,
                        "offending_peer": sender,
                        "detail": violation_detail,
                    },
                )

    def _on_ring_confirm(self, pkt: dict, addr: tuple) -> None:
        """Handle a RING_CONFIRM message from a peer, verifying it against the derived state and aborting if there is a mismatch"""
        sender = pkt["sender_id"]
        payload = pkt["payload"]
        with self.lock:
            if self.sm.state != PeerState.SEEDING or not self.ceremony:
                return
            if not self.ceremony.derived_state:
                # The sender derived the ring before we did; check it once we have ours (tick).
                self._early_rings.append((sender, payload))
                return
            ring_mismatch = self._check_ring_confirm_locked(sender, payload)
        if ring_mismatch:
            self._send_ring_mismatch(sender)

    def _check_ring_confirm_locked(self, sender: int, payload: dict) -> bool:
        """Record one RING_CONFIRM; returns True on a genuine mismatch."""
        if not self.ceremony.verify_ring_confirm(sender, payload):
            self.sm.abort(ErrorCode.RING_MISMATCH.value)
            return True
        self.ring_confirmed_peers.add(sender)
        if set(self.ceremony.live_peer_ids).issubset(self.ring_confirmed_peers) and self.sm.state == PeerState.SEEDING:
            self.sm.transition(PeerState.DEALT)
            self._log("All RING_CONFIRM received -> state DEALT")
        return False

    def _send_ring_mismatch(self, sender: int) -> None:
        for pid in self._other_live_peers():
            self.reliable.send_reliable(
                pid,
                int(MsgType.ERROR),
                {
                    "code": ErrorCode.RING_MISMATCH.value,
                    "offending_peer": sender,
                    "detail": "RING_CONFIRM disagrees with derived state",
                },
            )

    def _other_live_peers(self) -> list[int]:
        if not self.ceremony:
            return []
        return [pid for pid in self.ceremony.live_peer_ids if pid != self.ceremony.my_peer_id]

    def tick(self) -> None:
        """Perform periodic checks and actions based on the current state, including lobby management, peer discovery, and randomness ceremony progress"""
        now = time.monotonic()
        lobby_actions: list[tuple[str, dict]] = []
        send_commit: str | None = None
        send_reveal: str | None = None
        send_ring: dict | None = None
        send_disconnect: str | None = None
        ring_mismatch_from: list[int] = []

        with self.lock:
            state = self.sm.state
            if state == PeerState.LOBBY_SEARCHING:
                lobby_actions = self.lobby.tick(now=now)
                for action, _ in lobby_actions:
                    if action == "LEAVE_TO_IDLE":
                        self.sm.transition(PeerState.IDLE)

            elif state == PeerState.DISCOVERING:
                self._evaluate_hello_barrier_locked(now)
                if self.sm.state == PeerState.ABORTED:
                    send_disconnect = DisconnectReason.QUORUM_LOST.value

            elif state == PeerState.SEEDING and self.ceremony:
                if not self.sent_seed_commit:
                    self.sent_seed_commit = True
                    send_commit = self.ceremony.my_commitment_hex

                if self.ceremony.all_commits_received() and self.ceremony.reveal_started_at is None:
                    self.ceremony.reveal_started_at = now
                if not self.ceremony.all_commits_received():
                    if (now - self.ceremony.started_at) >= T_SEED_TIMEOUT:
                        missing = [p for p in self.ceremony.live_peer_ids if p not in self.ceremony.commits]
                        self.ceremony.drop_peers(missing)
                elif not self.ceremony.all_reveals_received():
                    if (now - self.ceremony.reveal_started_at) >= T_SEED_TIMEOUT:
                        missing = [p for p in self.ceremony.live_peer_ids if p not in self.ceremony.reveals]
                        self.ceremony.drop_peers(missing)
                if len(self.ceremony.live_peer_ids) < MIN_PLAYERS:
                    self.sm.abort(DisconnectReason.QUORUM_LOST.value)
                    send_disconnect = DisconnectReason.QUORUM_LOST.value

                if self.sm.state == PeerState.SEEDING:
                    if self.ceremony.all_commits_received() and not self.sent_seed_reveal:
                        self.sent_seed_reveal = True
                        send_reveal = self.ceremony.my_nonce_hex
                    elif self.ceremony.shared_seed is None and self.ceremony.all_reveals_received():
                        self.ceremony.finalize_seed()
                        derived = self.ceremony.derive_session_setup(self.decks_by_age)
                        if not self.sent_ring_confirm:
                            self.sent_ring_confirm = True
                            my_seat = derived["my_seat"]
                            wonder = derived["wonders_by_seat"][my_seat]
                            send_ring = {
                                "seat": my_seat,
                                "wonder_board": wonder["board"],
                                "wonder_side": wonder["side"],
                            }
                            self.ring_confirmed_peers.add(self.ceremony.my_peer_id)
                            if set(self.ceremony.live_peer_ids).issubset(self.ring_confirmed_peers):
                                self.sm.transition(PeerState.DEALT)
                                self._log("All RING_CONFIRM received -> state DEALT")
                        held, self._early_rings = self._early_rings, []
                        for sender, payload in held:
                            if self._check_ring_confirm_locked(sender, payload):
                                ring_mismatch_from.append(sender)

        for action, data in lobby_actions:
            if action == "BROADCAST_PRESENCE":
                self._send_lobby_msg(MsgType.LOBBY_PRESENCE, data)
            elif action == "BROADCAST_LEAVE":
                self._send_lobby_msg(MsgType.LOBBY_LEAVE, data)
            elif action == "BROADCAST_VOTE":
                self._send_lobby_msg(MsgType.LOBBY_START_VOTE, data)

        if send_commit is not None:
            for pid in self._other_live_peers():
                self.reliable.send_reliable(pid, int(MsgType.SEED_COMMIT), {"commitment": send_commit})

        if send_reveal is not None:
            for pid in self._other_live_peers():
                self.reliable.send_reliable(pid, int(MsgType.SEED_REVEAL), {"nonce": send_reveal})

        if send_ring is not None:
            for pid in self._other_live_peers():
                self.reliable.send_reliable(pid, int(MsgType.RING_CONFIRM), send_ring)

        for sender in ring_mismatch_from:
            self._send_ring_mismatch(sender)

        if send_disconnect is not None:
            # DISCONNECT is best-effort (§8.1), so it is sent without the reliability layer.
            for pid in list(self.reliable.channels.keys()):
                self.reliable.send_unreliable(pid, int(MsgType.DISCONNECT), {"reason": send_disconnect})