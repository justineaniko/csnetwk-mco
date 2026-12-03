"""test_ping.py - checks ping.py (PING/PONG RTT). Run: python3 test_ping.py"""
import time
from net import UdpSocket
from reliable import ReliableLayer
from ping import Pinger

S = b"T" * 16
ua, ub = UdpSocket(0), UdpSocket(0)
la, lb = ReliableLayer(ua, 1, S), ReliableLayer(ub, 2, S)
pa, pb = Pinger(la), Pinger(lb)
ua.start_receiving(); ub.start_receiving()
la.add_peer(2, ("127.0.0.1", ub.port)); lb.add_peer(1, ("127.0.0.1", ua.port))

ok_all = True
def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print("PASS" if cond else "FAIL", "-", name, detail)

before = time.time()
pa.ping(2)
time.sleep(0.5)
check("PONG comes back and RTT is recorded", 2 in pa.rtt, "rtt=%s" % pa.rtt.get(2))
check("RTT is a sensible number (0 to 0.5 s)", 0 <= pa.rtt.get(2, -1) < 0.5)
check("last_pong time is recorded", pa.last_pong.get(2, 0) >= before)
ch = la.channels[2]
check("PING does not use seq numbers / reliability", ch.next_seq == 1 and ch.pending is None)
check("peer 2 did not record a PONG (it only answered)", 1 not in pb.rtt)
print("\nALL PASSED" if ok_all else "\nSOME FAILED")
