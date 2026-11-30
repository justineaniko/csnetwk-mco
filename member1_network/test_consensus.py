"""
test_consensus.py - checks consensus.py (DISCONNECT + TIMEOUT vote, RFC 7WD-1 §7.9/§11.3).
Run: python3 test_consensus.py   (takes about 45 seconds: the spec's timeouts are real)
"""
import io, time, contextlib
from net import UdpSocket
from reliable import ReliableLayer
from ping import Pinger
from errors import ErrorReporter
from consensus import Consensus

S = b"T" * 16
ok_all = True
def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print("PASS" if cond else "FAIL", "-", name, detail)

def make_game(ids, silent=()):
    P = {}
    for pid in ids:
        u = UdpSocket(0); l = ReliableLayer(u, pid, S)
        P[pid] = (u, l, Consensus(l, Pinger(l), ErrorReporter(l)))
        if pid not in silent:
            u.start_receiving()          # a silent peer never reads or answers anything
    for a in ids:
        for b in ids:
            if a != b:
                P[a][1].add_peer(b, ("127.0.0.1", P[b][0].port))
    return P

def wait_for(cond, timeout):
    end = time.time() + timeout
    while time.time() < end and not cond():
        time.sleep(0.1)
    return cond()

quiet = contextlib.redirect_stdout(io.StringIO())
quiet.__enter__()

# ---- 1. voluntary quit ----
P = make_game([1, 2, 3])
P[1][2].quit()
time.sleep(0.5)
r1 = (1 in P[2][2].disconnected, 1 in P[3][2].disconnected)

# ---- 2. silent peer is voted out by everyone ----
P = make_game([1, 2, 3, 4], silent=[4])
start = time.time()
P[1][1].send_reliable(4, 0x19, {"text": "are you there?"})   # peer 1's channel to 4 will fail
done = wait_for(lambda: all(4 in P[i][2].disconnected for i in (1, 2, 3)), 40)
took = time.time() - start
r2 = (done, took, [sorted(P[i][2].live_peers()) for i in (1, 2, 3)])

# ---- 3. false alarm: only peer 1 thinks peer 3 is gone, peer 2 can still reach it ----
P = make_game([1, 2, 3])
P[1][2].start_incident(3)
time.sleep(12)
r3 = [3 in P[i][2].disconnected for i in (1, 2, 3)]

quiet.__exit__(None, None, None)

check("quit: every other peer marks the quitter disconnected", all(r1))
check("silent peer: peers 1, 2 and 3 all mark peer 4 DISCONNECTED", r2[0], "after %.1fs" % r2[1])
check("silent peer: everyone agrees on who is left", r2[2] == [[2, 3], [1, 3], [1, 2]], str(r2[2]))
check("false alarm: a peer that still answers PINGs is NOT voted out", r3 == [False, False, False], str(r3))
print("\nALL PASSED" if ok_all else "\nSOME FAILED")
