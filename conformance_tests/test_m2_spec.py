"""Member 2 vs RFC 7WD-1 §7.1-7.6, §8.3, §9 — unit checks + real end-to-end runs over Member 1's sockets."""
import io, sys, json, hashlib, time, contextlib, collections
from common import check, wait_for, summary, REPO
import member2_session_setup.lobby as L
import member2_session_setup.ceremony as CER
import member2_session_setup.constants as K
from member2_session_setup.session_manager import SessionSetupManager
from member2_session_setup.constants import PeerState
from net import UdpSocket
from reliable import ReliableLayer
from packet import pack_packet, unpack_packet
import cards_db

# ---------- §7.2 ----------
check("§7.2", "session_id = SHA256(room_code)[0:16]",
      L.derive_session_id_bytes("cs-netwk-w3") == hashlib.sha256(b"cs-netwk-w3").digest()[:16])
m = L.LobbyManager("r", "A", "127.0.0.1", 5000)
check("§8.2", "lobby_peer_id is 32 lowercase hex chars", len(m.lobby_peer_id) == 32 and m.lobby_peer_id == m.lobby_peer_id.lower())

# ---------- §7.4 ACK counting ----------
def lobby(me, others, t0=1e6):
    lm = L.LobbyManager("r", me, "127.0.0.1", 5000, lobby_peer_id=me)
    lm.started_at = t0; lm.last_roster_change = t0
    for o in others:
        lm.handle_presence({"lobby_peer_id": o, "display_name": o, "host": "127.0.0.1", "port": 5001}, now=t0)
    return lm
A = lobby("a"*32, ["b"*32, "c"*32])
acts = A.tick(now=1e6 + 4)
vote = [p for a, p in acts if a == "BROADCAST_VOTE"][0]
h = L.compute_participants_hash(vote["participants"])
check("§7.4", "LOBBY_START_VOTE participants are the full roster sorted ascending", vote["participants"] == sorted(vote["participants"]))
ack_from_b = A.handle_start_vote(vote)  # what any matching peer would send
check("§8.3", "LOBBY_START_ACK carries participants_hash = SHA256 of the list (64 hex)", ack_from_b and len(ack_from_b["participants_hash"]) == 64)
# A also hears its OWN ack (broadcast loops back) plus B's ack. C never acks (C's roster disagrees).
A.handle_start_ack(dict(ack_from_b)); A.handle_start_ack(dict(ack_from_b))
check("§7.4", "lobby does NOT close when one participant (C) never sent a matching ACK",
      not A.closed, f"closed={A.closed} after only A's own ACK + B's ACK")
# duplicate re-ACK from the same peer (spec says peers SHOULD re-ACK each re-proposal)
D = lobby("a"*32, ["b"*32, "c"*32, "d"*32]); acts = D.tick(now=1e6 + 4)
vote = [p for a, p in acts if a == "BROADCAST_VOTE"][0]; ack = D.handle_start_vote(vote)
for _ in range(3): D.handle_start_ack(dict(ack))     # B re-ACKs three re-proposals
check("§7.4", "the same peer re-ACKing several times is counted once, not as several peers",
      not D.closed, f"closed={D.closed} with only peer B (3 times) acking")

# ---------- §7.4 forced vote at T_LOBBY_TIMEOUT gets a full round ----------
F = lobby("a"*32, ["b"*32, "c"*32])
for o in ["b"*32, "c"*32]:
    F.handle_presence({"lobby_peer_id": o, "display_name": o, "host": "h", "port": 1}, now=1e6 + K.T_LOBBY_TIMEOUT - 1)
t = 1e6 + K.T_LOBBY_TIMEOUT
a1 = [a for a, _ in F.tick(now=t)]; a2 = [a for a, _ in F.tick(now=t + 0.05)]
check("§7.4", "forced final vote at T_LOBBY_TIMEOUT waits for ACKs before giving up",
      "BROADCAST_VOTE" in a1 and "LEAVE_TO_IDLE" not in a2, f"tick at +0s: {a1}; tick 50 ms later: {a2}")

# ---------- §7.6 derivation vs an independent implementation of the spec ----------
nonces = {1: bytes(range(32)), 2: bytes(range(32, 64)), 3: bytes(range(64, 96))}
cer = CER.RandomnessCeremony(2, [1, 2, 3])
for pid, n in nonces.items():
    cer.commits[pid] = hashlib.sha256(n).hexdigest()
    ok, _ = cer.record_and_verify_reveal(pid, n.hex())
seed = cer.finalize_seed()
my_seed = hashlib.sha256(nonces[1] + nonces[2] + nonces[3]).digest()
check("§7.6", "seed = SHA256(n_1 || n_2 || n_3) in ascending peer id", seed == my_seed)
names = lambda age: [c["name"] for c in cards_db.CARDS.values() if c["age"] == age and c["color"] != "PURPLE" and c.get("min_players", 3) <= 3]
decks = {a: names(a) for a in (1, 2, 3)}
d = cer.derive_session_setup(decks)
ring = sorted([1, 2, 3], key=lambda p: hashlib.sha256(my_seed + bytes([p])).digest())
check("§7.6", "ring order = sort by SHA256(seed || peer_id as 1 byte)", d["ring_order"] == ring, d["ring_order"])
boards = sorted(K.WONDER_BOARDS, key=lambda b: hashlib.sha256(my_seed + b.encode()).digest())[:3]
check("§7.6", "board for seat i = i-th board sorted by SHA256(seed || board_name)",
      [d["wonders_by_seat"][s]["board"] for s in range(3)] == boards)
cer2 = CER.RandomnessCeremony(2, [1, 2, 3], use_both_sides=True); cer2.shared_seed = my_seed
d2 = cer2.derive_session_setup(decks)
sides = ["B" if int.from_bytes(hashlib.sha256(my_seed + b.encode() + b"side").digest(), "big") & 1 else "A" for b in boards]
check("§7.6", "side = low bit of SHA256(seed || board_name || 'side')", [d2["wonders_by_seat"][s]["side"] for s in range(3)] == sides)
check("§7.6", "seat i's left neighbour is seat i-1, right is seat i+1 (mod k)",
      (d["left_neighbor_seat"], d["right_neighbor_seat"]) == ((d["my_seat"] - 1) % 3, (d["my_seat"] + 1) % 3))
check("§7.6", "k+2 guilds are selected for Age III", len(d["guilds"]) == 5)
check("§7.7", "every seat gets a 7-card hand in each Age", all(len(h) == 7 for a in (1, 2, 3) for h in d["hands_by_age"][a].values()))

# ---------- names must match Member 3's card database ----------
m3_guilds = {c["name"] for c in cards_db.CARDS.values() if c["color"] == "PURPLE"}
check("§7.6/App.A", "every Guild name Member 2 can deal exists in Member 3's card database",
      set(K.GUILD_CARDS) <= m3_guilds, f"only in M2: {sorted(set(K.GUILD_CARDS) - m3_guilds)}; only in M3: {sorted(m3_guilds - set(K.GUILD_CARDS))}")
m3_boards = {w["name"] for w in cards_db.WONDERS.values()}
check("§7.6/App.A", "every Wonder board name matches Member 3's database", set(K.WONDER_BOARDS) == m3_boards)

# ---------- real end-to-end: 3 peers, real sockets, Member 1's layer ----------
def run_session(k=3, room="conf-room", loss=0.0, seed=None):
    import random
    rnd = random.Random(seed)
    peers = []
    for i in range(k):
        lob = UdpSocket(7777, reuse=True); game = UdpSocket(0)
        if loss:
            real = game.send_to
            def lossy(addr, data, real=real):
                if rnd.random() < loss: return
                real(addr, data)
            game.send_to = lossy
        rel = ReliableLayer(game, 0, b"\x00" * 16)
        mgr = SessionSetupManager(lob, game, rel, room, f"P{i}", "127.0.0.1", decks, verbose=False)
        mgr.register_handlers(); peers.append((lob, game, rel, mgr))
    for lob, game, rel, mgr in peers:
        lob.start_receiving(); game.start_receiving()
    for p in peers: p[3].start_seeking()
    done = wait_for(lambda: all(p[3].sm.state in (PeerState.DEALT, PeerState.ABORTED, PeerState.IDLE) for p in peers), 40)
    out = []
    for lob, game, rel, mgr in peers:
        mgr.stop()
        st = mgr.ceremony.derived_state if mgr.ceremony else None
        out.append((mgr.sm.state, mgr.sm.abort_reason, mgr.lobby.manifest.my_peer_id if mgr.lobby.manifest else None,
                    st and st["ring_order"], st and st["my_seat"], mgr.ceremony and mgr.ceremony.shared_seed))
    time.sleep(0.3)
    return out

with contextlib.redirect_stdout(io.StringIO()):
    runs = [run_session(3, room=f"room-{i}") for i in range(4)]
ok_runs = 0; reasons = collections.Counter()
for out in runs:
    states = [o[0] for o in out]
    if all(s == PeerState.DEALT for s in states) and len({o[3] and tuple(o[3]) for o in out}) == 1 and len({o[5] for o in out}) == 1 \
       and sorted(o[2] for o in out) == [1, 2, 3] and sorted(o[4] for o in out) == [0, 1, 2]:
        ok_runs += 1
    else:
        reasons[str([(o[0].value, o[1]) for o in out])] += 1
check("§7.3-7.6/§9", "3 peers on real sockets: lobby closes, HELLO, seed and RING_CONFIRM all agree, everyone reaches DEALT",
      ok_runs == len(runs), f"{ok_runs}/{len(runs)} runs fully succeeded; failures: {dict(reasons)}")

with contextlib.redirect_stdout(io.StringIO()):
    lossy_runs = [run_session(3, room=f"lossy-{i}", loss=0.1, seed=i) for i in range(4)]
ok_l = 0; reasons = collections.Counter()
for out in lossy_runs:
    if all(o[0] == PeerState.DEALT for o in out) and len({o[5] for o in out}) == 1: ok_l += 1
    else: reasons[str([(o[0].value, o[1]) for o in out])] += 1
check("§6/§7.5-7.6", "same, with 10% game-packet loss (reliability layer should hide it)",
      ok_l == len(lossy_runs), f"{ok_l}/{len(lossy_runs)} runs succeeded; failures: {dict(reasons)}")

summary()
