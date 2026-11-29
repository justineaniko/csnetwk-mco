"""
test_reliable.py - checks Member 1's reliability layer (RFC 7WD-1, Section 6).

Run from the member1_network folder:
    python3 test_reliable.py

Each test prints PASS or FAIL. Runs entirely on localhost; no network needed.
"""
import random
import sys
import threading
import time

from net import UdpSocket
from packet import pack_packet
from reliable import ReliableLayer

SESSION = b"T" * 16
CHAT = 0x19  # GROUP_MESSAGE, used as a generic reliable message type


def make_peer(my_id, drop_rate=0.0, verbose=False):
    udp = UdpSocket(0, verbose=verbose)
    if drop_rate:
        real_send_to = udp.send_to

        def lossy_send_to(addr, data):
            if random.random() < drop_rate:
                if verbose:
                    print("   (dropped on purpose)")
                return
            real_send_to(addr, data)

        udp.send_to = lossy_send_to
    layer = ReliableLayer(udp, my_id, SESSION)
    got = []
    lock = threading.Lock()

    def on_chat(pkt, addr):
        with lock:
            got.append(pkt["payload"]["n"])

    layer.register(CHAT, on_chat)
    udp.start_receiving()
    return udp, layer, got


def connect(a_udp, a_layer, a_id, b_udp, b_layer, b_id):
    a_layer.add_peer(b_id, ("127.0.0.1", b_udp.port))
    b_layer.add_peer(a_id, ("127.0.0.1", a_udp.port))


def wait_for(cond, timeout):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return cond()


results = []


def report(name, ok, detail=""):
    results.append(ok)
    print(("PASS" if ok else "FAIL"), "-", name, ("(" + detail + ")" if detail else ""))


# ---------- Test 1: clean network, 10 messages arrive in order ----------
a_udp, a, _ = make_peer(1)
b_udp, b, b_got = make_peer(2)
connect(a_udp, a, 1, b_udp, b, 2)
for i in range(1, 11):
    a.send_reliable(2, CHAT, {"n": i})
ok = wait_for(lambda: len(b_got) >= 10, 5)
report("clean network: 10 messages, in order, once each",
       ok and b_got == list(range(1, 11)), "got %s" % b_got)

# ---------- Test 2: 30% packet loss both ways, 20 messages ----------
random.seed(7)
a_udp, a, _ = make_peer(1, drop_rate=0.3)
b_udp, b, b_got = make_peer(2, drop_rate=0.3)
connect(a_udp, a, 1, b_udp, b, 2)
for i in range(1, 21):
    a.send_reliable(2, CHAT, {"n": i})
ok = wait_for(lambda: len(b_got) >= 20, 40)
report("30% loss: 20 messages still arrive in order, no duplicates",
       ok and b_got == list(range(1, 21)), "got %d: %s" % (len(b_got), b_got))

# ---------- Test 3: duplicate datagram is delivered only once ----------
a_udp, a, _ = make_peer(1)
b_udp, b, b_got = make_peer(2)
connect(a_udp, a, 1, b_udp, b, 2)
raw = pack_packet(CHAT, 2, SESSION, 1, 1, 0, {"n": 99})
a_udp.sock.sendto(raw, ("127.0.0.1", b_udp.port))
a_udp.sock.sendto(raw, ("127.0.0.1", b_udp.port))
a_udp.sock.sendto(raw, ("127.0.0.1", b_udp.port))
time.sleep(0.5)
report("same seq sent 3 times is delivered once", b_got == [99], "got %s" % b_got)

# ---------- Test 4: out-of-order arrival is buffered and released in order ----------
a_udp, a, _ = make_peer(1)
b_udp, b, b_got = make_peer(2)
connect(a_udp, a, 1, b_udp, b, 2)
for seq in (3, 2, 1):
    a_udp.sock.sendto(pack_packet(CHAT, 0, SESSION, 1, seq, 0, {"n": seq}),
                      ("127.0.0.1", b_udp.port))
    time.sleep(0.05)
time.sleep(0.3)
report("seq 3,2,1 arriving backwards is delivered as 1,2,3", b_got == [1, 2, 3], "got %s" % b_got)

# ---------- Test 5: dead peer -> channel fails after RETRY_MAX ----------
a_udp, a, _ = make_peer(1)
dead = UdpSocket(0)  # bound but never reads or replies
a.add_peer(9, ("127.0.0.1", dead.port))
start = time.time()
a.send_reliable(9, CHAT, {"n": 1})
ok = wait_for(lambda: a.channels[9].failed, 15)
took = time.time() - start
report("unreachable peer: channel marked failed after 6 timeouts",
       ok and 7 < took < 13, "took %.1fs, expected ~9.4s" % took)
a.send_reliable(9, CHAT, {"n": 2})
time.sleep(0.3)
report("failed channel sends nothing more", a.channels[9].pending is None)

# ---------- Test 6: handler that replies does not freeze (no deadlock) ----------
a_udp, a, a_got = make_peer(1)
b_udp, b, _ = make_peer(2)
connect(a_udp, a, 1, b_udp, b, 2)


def echo(pkt, addr):
    b.send_reliable(1, CHAT, {"n": pkt["payload"]["n"] * 10})


b.register(CHAT, echo)
a.send_reliable(2, CHAT, {"n": 4})
report("handler that sends a reply does not deadlock",
       wait_for(lambda: a_got == [40], 3), "got %s" % a_got)

print()
print("%d/%d passed" % (sum(results), len(results)))
sys.exit(0 if all(results) else 1)
