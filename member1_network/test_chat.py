"""test_chat.py - checks chat.py (DIRECT_MESSAGE / GROUP_MESSAGE). Run: python3 test_chat.py"""
import io, sys, time, contextlib
from net import UdpSocket
from reliable import ReliableLayer
from chat import Chat

S = b"T" * 16
peers = {}
for pid in (1, 2, 3):
    u = UdpSocket(0); l = ReliableLayer(u, pid, S); c = Chat(l); u.start_receiving()
    peers[pid] = (u, l, c)
for a in peers:
    for b in peers:
        if a != b:
            peers[a][1].add_peer(b, ("127.0.0.1", peers[b][0].port))

ok_all = True
def check(name, cond):
    global ok_all
    ok_all &= bool(cond)
    print("PASS" if cond else "FAIL", "-", name)

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    r1 = peers[1][2].send_dm(2, "hi peer 2")
    r2 = peers[1][2].send_gm("hello everyone")
    r3 = peers[1][2].send_dm(2, "x" * 1001)
    r4 = peers[1][2].send_gm("é" * 600)   # 1200 bytes, 600 chars
    time.sleep(1)
out = buf.getvalue()
check("send_dm returns True", r1 is True)
check("send_gm returns True", r2 is True)
check("DM arrives at peer 2 only", out.count("[DM from 1] hi peer 2") == 1)
check("GM arrives at peers 2 and 3", out.count("[ALL from 1] hello everyone") == 2)
check("over 1000 bytes is rejected (returns False)", r3 is False)
check("limit counts bytes, not characters", r4 is False)
check("rejected messages are never sent", "xxxx" not in out and "éé" not in out)
print("\nALL PASSED" if ok_all else "\nSOME FAILED")
