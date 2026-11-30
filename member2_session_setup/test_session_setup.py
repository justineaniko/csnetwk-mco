"""
test_session_setup.py - checks Member 2's session setup, lobby, and randomness ceremony.

Run from the folder containing this script:
    python3 test_session_setup.py

Or run from the repo root:
    python3 -m <folder_name>.test_session_setup

Each test prints PASS or FAIL. Runs locally without requiring external network access.
"""
import importlib.util
import os
import sys
import types

HERE = os.path.dirname(os.path.abspath(__file__))
PARENT = os.path.dirname(HERE)
PKG_NAME = os.path.basename(HERE)

if PARENT not in sys.path:
    sys.path.insert(0, PARENT)

pkg = sys.modules.get(PKG_NAME)
if pkg is None:
    pkg = types.ModuleType(PKG_NAME)
    pkg.__path__ = [HERE]
    pkg.__package__ = PKG_NAME
    sys.modules[PKG_NAME] = pkg


def _load_submodule(mod_name):
    full_name = f"{PKG_NAME}.{mod_name}"
    if full_name in sys.modules:
        return sys.modules[full_name]
    file_path = os.path.join(HERE, f"{mod_name}.py")
    spec = importlib.util.spec_from_file_location(full_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load {full_name} from {file_path}")
    module = importlib.util.module_from_spec(spec)
    module.__package__ = PKG_NAME
    sys.modules[full_name] = module
    spec.loader.exec_module(module)
    setattr(pkg, mod_name, module)
    return module


ceremony_mod = _load_submodule("ceremony")
constants_mod = _load_submodule("constants")
lobby_mod = _load_submodule("lobby")
session_manager_mod = _load_submodule("session_manager")
state_machine_mod = _load_submodule("state_machine")

RandomnessCeremony = ceremony_mod.RandomnessCeremony
SeededPRNG = ceremony_mod.SeededPRNG
ErrorCode = constants_mod.ErrorCode
MsgType = constants_mod.MsgType
PeerState = constants_mod.PeerState
T_LOBBY_QUIET = constants_mod.T_LOBBY_QUIET
T_LOBBY_STALE = constants_mod.T_LOBBY_STALE
LobbyManager = lobby_mod.LobbyManager
compute_participants_hash = lobby_mod.compute_participants_hash
derive_session_id_bytes = lobby_mod.derive_session_id_bytes
SessionSetupManager = session_manager_mod.SessionSetupManager
PeerStateMachine = state_machine_mod.PeerStateMachine

SAMPLE_DECKS = {
    1: [f"Age1_Card_{i}" for i in range(30)],
    2: [f"Age2_Card_{i}" for i in range(30)],
    3: [f"Age3_Card_{i}" for i in range(30)],
}


class DummyLobbyUdp:
    """Minimal mock of UdpSocket for deterministic lobby unit tests."""

    def __init__(self, port=7777):
        self.port = port
        self.handlers = {}
        self.sent = []

    def register(self, ptype, handler):
        self.handlers[ptype] = handler

    def send_broadcast(self, data, port=7777):
        self.sent.append((port, data))


class DummyGameUdp:
    """Minimal mock of game UdpSocket with a bound port."""

    def __init__(self, port=51001):
        self.port = port


class DummyReliableLayer:
    """Minimal mock of ReliableLayer for testing ceremony and error dispatch."""

    def __init__(self, my_id, session_id):
        self.my_id = my_id
        self.session_id = session_id
        self.channels = {}
        self.handlers = {}
        self.sent_messages = []

    def register(self, ptype, handler):
        self.handlers[ptype] = handler

    def add_peer(self, peer_id, addr):
        self.channels[peer_id] = addr

    def send_reliable(self, peer_id, ptype, payload):
        self.sent_messages.append((self.my_id, peer_id, ptype, payload))


results = []


def report(name, ok, detail=""):
    results.append(ok)
    print(("PASS" if ok else "FAIL"), "-", name, ("(" + detail + ")" if detail else ""))


# ---------- Test 1: valid and invalid state machine transitions ----------
sm = PeerStateMachine()
ok_init = sm.state == PeerState.IDLE
ok_invalid = not sm.transition(PeerState.SEEDING)
ok_valid = (
    sm.transition(PeerState.LOBBY_SEARCHING)
    and sm.transition(PeerState.INIT)
    and sm.transition(PeerState.DISCOVERING)
    and sm.transition(PeerState.SEEDING)
    and sm.transition(PeerState.DEALT)
)
report(
    "state machine enforces valid transitions and blocks invalid jumps",
    ok_init and ok_invalid and ok_valid,
    "state=%s" % sm.state,
)

# ---------- Test 2: stale peer pruning, quiet vote, and deterministic manifest ----------
base = 1000.0
m1 = LobbyManager(
    "room-42",
    "P1",
    "127.0.0.1",
    5001,
    lobby_peer_id="b-peer",
    started_at=base,
    last_roster_change=base,
)
m1.handle_presence(
    {"lobby_peer_id": "a-peer", "display_name": "P2", "host": "127.0.0.1", "port": 5002},
    now=base + 0.5,
)
m1.handle_presence(
    {"lobby_peer_id": "c-peer", "display_name": "P3", "host": "127.0.0.1", "port": 5003},
    now=base + 0.6,
)
m1.handle_presence(
    {"lobby_peer_id": "d-ghost", "display_name": "P4", "host": "127.0.0.1", "port": 5004},
    now=base + 0.6,
)

# Refresh active peers before T_LOBBY_STALE while letting d-ghost go stale
t_refresh = base + T_LOBBY_STALE - 1.0
m1.handle_presence(
    {"lobby_peer_id": "a-peer", "display_name": "P2", "host": "127.0.0.1", "port": 5002},
    now=t_refresh,
)
m1.handle_presence(
    {"lobby_peer_id": "c-peer", "display_name": "P3", "host": "127.0.0.1", "port": 5003},
    now=t_refresh,
)

t_prune = base + T_LOBBY_STALE + 1.0
m1.tick(now=t_prune)
stale_removed = "d-ghost" not in m1.roster and {"a-peer", "b-peer", "c-peer"}.issubset(m1.roster.keys())

actions = m1.tick(now=t_prune + T_LOBBY_QUIET + 1.0)
votes = [payload for act, payload in actions if act == "BROADCAST_VOTE"]
vote_ok = len(votes) == 1 and votes[0]["participants"] == ["a-peer", "b-peer", "c-peer"]

phash = compute_participants_hash(votes[0]["participants"])
m1.handle_start_ack({"lobby_peer_id": "a-peer", "participants_hash": phash})
m1.handle_start_ack({"lobby_peer_id": "c-peer", "participants_hash": phash})
manifest_ok = (
    m1.closed
    and m1.manifest is not None
    and m1.manifest.my_peer_id == 2
    and m1.manifest.peers_by_id[1]["lobby_peer_id"] == "a-peer"
    and m1.manifest.peers_by_id[3]["lobby_peer_id"] == "c-peer"
)
report(
    "lobby prunes stale peers, starts vote after quiet period, and builds sorted manifest",
    stale_removed and vote_ok and manifest_ok,
    "my_peer_id=%s" % (m1.manifest.my_peer_id if m1.manifest else None),
)

# ---------- Test 3: commit-reveal produces identical shared seed and hands ----------
peers = [1, 2, 3]
c1 = RandomnessCeremony(1, peers, use_both_sides=True)
c2 = RandomnessCeremony(2, peers, use_both_sides=True)
c3 = RandomnessCeremony(3, peers, use_both_sides=True)

for c in (c1, c2, c3):
    c.record_commit(1, c1.my_commitment_hex)
    c.record_commit(2, c2.my_commitment_hex)
    c.record_commit(3, c3.my_commitment_hex)

reveals_ok = True
for c in (c1, c2, c3):
    for pid, nonce in [(1, c1.my_nonce_hex), (2, c2.my_nonce_hex), (3, c3.my_nonce_hex)]:
        ok, _ = c.record_and_verify_reveal(pid, nonce)
        reveals_ok = reveals_ok and ok

s1, s2, s3 = c1.finalize_seed(), c2.finalize_seed(), c3.finalize_seed()
d1 = c1.derive_session_setup(SAMPLE_DECKS)
d2 = c2.derive_session_setup(SAMPLE_DECKS)
hands_ok = all(
    len(d1["hands_by_age"][age][seat]) == 7
    for age in (1, 2, 3)
    for seat in range(len(peers))
)
report(
    "commit-reveal derives matching seed, ring, wonders, guilds, and 7-card hands",
    c1.all_commits_received()
    and reveals_ok
    and s1 == s2 == s3
    and d1["ring_order"] == d2["ring_order"]
    and d1["wonders_by_seat"] == d2["wonders_by_seat"]
    and d1["guilds"] == d2["guilds"]
    and len(d1["guilds"]) == len(peers) + 2
    and hands_ok,
    "ring=%s" % d1["ring_order"],
)

# ---------- Test 4: reveal mismatch emits COMMITMENT_MISMATCH and drops peer ----------
sid = derive_session_id_bytes("test-mismatch")
l_udp = DummyLobbyUdp()
g_udp = DummyGameUdp(51001)
rel = DummyReliableLayer(1, sid)

mgr = SessionSetupManager(
    l_udp, g_udp, rel, "test-mismatch", "P1", "127.0.0.1", SAMPLE_DECKS, verbose=False
)
mgr.register_handlers()
mgr.sm.state = PeerState.SEEDING
mgr.ceremony = RandomnessCeremony(1, [1, 2, 3])
mgr.ceremony.record_commit(2, "00" * 32)
mgr.ceremony.record_commit(3, mgr.ceremony.my_commitment_hex)

rel.handlers[MsgType.SEED_REVEAL](
    {"sender_id": 2, "payload": {"nonce": "ff" * 32}},
    ("127.0.0.1", 51002),
)

errors = [msg for msg in rel.sent_messages if msg[2] == int(MsgType.ERROR)]
report(
    "invalid SEED_REVEAL sends COMMITMENT_MISMATCH error and excludes offending peer",
    len(errors) >= 1
    and errors[0][3]["code"] == ErrorCode.COMMITMENT_MISMATCH.value
    and 2 not in mgr.ceremony.live_peer_ids,
    "errors=%d" % len(errors),
)

# ---------- Test 5: SeededPRNG stays strictly within bounds ----------
prng = SeededPRNG(b"\x01" * 32)
samples = [prng.randbelow(7) for _ in range(200)]
report(
    "SeededPRNG.randbelow stays within [0, n)",
    all(0 <= x < 7 for x in samples),
    "min=%d, max=%d" % (min(samples), max(samples)),
)

print()
print("%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)