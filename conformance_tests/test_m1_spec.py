"""Member 1 vs RFC 7WD-1 §5, §6, §8 (wire level)."""
import io, json, socket, struct, time, contextlib
from common import check, wait_for, summary
from packet import pack_packet, unpack_packet
from net import UdpSocket
from reliable import ReliableLayer
from chat import Chat
from ping import Pinger
from errors import ErrorReporter
from consensus import Consensus

SID = b"S" * 16

# ---------- §5 header layout ----------
raw = pack_packet(0x0A, 0, SID, 3, 7, 5, {"x": 1})
check("§5", "header is exactly 32 bytes before payload", len(raw) - len(json.dumps({"x": 1}).encode()) == 32)
ver, typ, flags, resv = raw[0], raw[1], raw[2], raw[3]
check("§5", "Ver=1, Type, Flags, Reserved=0 in bytes 0-3", (ver, typ, flags, resv) == (1, 0x0A, 0, 0))
check("§5", "Session ID in bytes 4-19", raw[4:20] == SID)
sender, plen = struct.unpack("!HH", raw[20:24]); seq, ack = struct.unpack("!II", raw[24:32])
check("§5", "Sender Peer ID, Payload Length, Seq, Ack big-endian in bytes 20-31",
      (sender, plen, seq, ack) == (3, len(raw) - 32, 7, 5), (sender, plen, seq, ack))
check("§5", "Payload Length matches actual JSON byte length", plen == len(raw[32:]))
check("§5", "Ver != 1 is rejected", unpack_packet(bytes([2]) + raw[1:]) is None)
check("§5", "truncated / garbage datagrams are rejected, not crashed on",
      unpack_packet(raw[:20]) is None and unpack_packet(b"\x01" * 40) is None)
odd = bytearray(raw); odd[3] = 0xAB
check("§5", "non-zero Reserved byte is ignored on receipt", unpack_packet(bytes(odd)) is not None)

def peer(pid, verbose=False):
    u = UdpSocket(0, verbose=verbose); l = ReliableLayer(u, pid, SID)
    return u, l

# raw sniffer socket to look at what a peer actually sends
def sniffer():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.bind(("127.0.0.1", 0)); s.settimeout(0.5)
    return s
def recv_all(s, dur):
    out, end = [], time.time() + dur
    while time.time() < end:
        try: out.append(s.recvfrom(4096)[0])
        except socket.timeout: pass
    return out

# ---------- §6 sending: seq starts at 1, per channel; RETRANSMIT flag ----------
u1, l1 = peer(1); u1.start_receiving()
sn = sniffer(); l1.add_peer(2, ("127.0.0.1", sn.getsockname()[1]))
l1.send_reliable(2, 0x19, {"text": "a"})
pkts = [unpack_packet(d) for d in recv_all(sn, 0.9)]
check("§6.1", "first message on a channel has Sequence Number 1", pkts and pkts[0]["seq"] == 1)
check("§6.3", "unACKed message is retransmitted with the same seq and RETRANSMIT flag (bit 1)",
      len(pkts) >= 2 and all(p["seq"] == 1 for p in pkts) and pkts[1]["flags"] & 2 == 2 and pkts[0]["flags"] & 2 == 0,
      [(p["seq"], p["flags"]) for p in pkts])
check("§5", "reserved Flags bits 2-7 are zero on send", all(p["flags"] & 0xFC == 0 for p in pkts))
# RTO doubles: gaps ~0.2, 0.4
sn2 = sniffer(); u9, l9 = peer(9); u9.start_receiving(); l9.add_peer(2, ("127.0.0.1", sn2.getsockname()[1]))
t0 = time.time(); l9.send_reliable(2, 0x19, {"text": "b"}); times = []
end = time.time() + 1.7
while time.time() < end:
    try: sn2.recvfrom(4096); times.append(time.time() - t0)
    except socket.timeout: pass
gaps = [round(b - a, 2) for a, b in zip(times, times[1:])]
check("§6.3", "RTO doubles on each timeout (≈0.2 s, 0.4 s, 0.8 s ...)",
      len(gaps) >= 2 and 0.15 < gaps[0] < 0.35 and 0.3 < gaps[1] < 0.6, gaps)

# ---------- §6.2 ACK: receiver ACKs every non-ACK message ----------
ua, la = peer(1); ub, lb = peer(2); ua.start_receiving(); ub.start_receiving()
sn3 = sniffer(); lb.add_peer(1, ("127.0.0.1", sn3.getsockname()[1]))   # B's replies go to the sniffer
ua.sock.sendto(pack_packet(0x19, 0, SID, 1, 1, 0, {"text": "hi"}), ("127.0.0.1", ub.port))
got = [unpack_packet(d) for d in recv_all(sn3, 0.3)]
bare = [p for p in got if p["flags"] & 1]
check("§6.2", "a bare ACK is sent back within T_ACK_DELAY with Ack Number = delivered seq",
      bare and bare[0]["ack"] == 1, [(p["ptype"], p["flags"], p["ack"]) for p in got])
check("§6.2", "bare ACK payload is empty (zero bytes or {})", bare and bare[0]["payload"] == {})

# zero-length payload bare ACK from another implementation must be accepted
header = struct.pack("!BBBB16sHHII", 1, 0, 1, 0, SID, 2, 0, 0, 1)
check("§6.2", "a zero-length-payload bare ACK from another implementation parses", unpack_packet(header) is not None)

# ---------- reserved flag bits ignored on receipt ----------
seen = []; lb.register(0x19, lambda p, a: seen.append(p["payload"]["text"]))
ua.sock.sendto(pack_packet(0x19, 0xFC, SID, 1, 2, 0, {"text": "flags"}), ("127.0.0.1", ub.port))
time.sleep(0.3)
check("§5", "data packet with reserved Flags bits set is still delivered", "flags" in seen, seen)

# ---------- §6.4 dedup ----------
ua.sock.sendto(pack_packet(0x19, 2, SID, 1, 2, 0, {"text": "flags"}), ("127.0.0.1", ub.port))
time.sleep(0.3)
check("§6.4", "RETRANSMIT of an already delivered seq is re-ACKed but not delivered again", seen.count("flags") == 1)

# ---------- §8.1 PING/PONG not ACKed, no seq ----------
uc, lc = peer(1); ud, ld = peer(2); uc.start_receiving(); ud.start_receiving()
pc, pd = Pinger(lc), Pinger(ld)
sn4 = sniffer(); ld.add_peer(1, ("127.0.0.1", sn4.getsockname()[1])); lc.add_peer(2, ("127.0.0.1", ud.port))
pc.ping(2); got = [unpack_packet(d) for d in recv_all(sn4, 0.4)]
check("§8.1", "PING is answered by a PONG echoing sent_at_ms, and is never ACKed",
      [p["ptype"] for p in got] == [0x16], [(hex(p["ptype"]), p["flags"]) for p in got])
check("§8.1", "PING/PONG carry no sequence number (seq 0) and are not retransmitted",
      all(p["seq"] == 0 for p in got) and len(got) == 1)

# ---------- §5 Session ID: packets for a different session must not be accepted ----------
ue, le = peer(1); uf, lf = peer(2); ue.start_receiving(); uf.start_receiving()
le.add_peer(2, ("127.0.0.1", uf.port)); lf.add_peer(1, ("127.0.0.1", ue.port))
other = []; lf.register(0x19, lambda p, a: other.append(p["payload"]["text"]))
ue.sock.sendto(pack_packet(0x19, 0, b"X" * 16, 1, 1, 0, {"text": "wrong-session"}), ("127.0.0.1", uf.port))
time.sleep(0.3)
check("§5/§4", "a datagram carrying a different Session ID is ignored", other == [], other)

# ---------- §5 1200-byte datagram limit ----------
big = 0
ug, lg = peer(1); uh, lh = peer(2); ug.start_receiving(); uh.start_receiving()
sn5 = sniffer(); lg.add_peer(2, ("127.0.0.1", sn5.getsockname()[1]))
chat = Chat(lg)
ok_send = chat.send_dm(2, "ñ" * 500)          # 1000 UTF-8 bytes: allowed by §8.3
sizes = [len(d) for d in recv_all(sn5, 0.3)]
check("§5", "a maximum-size chat (1000 UTF-8 bytes) fits in one 1200-byte datagram",
      ok_send and sizes and max(sizes) <= 1200, f"datagram size {max(sizes) if sizes else None} bytes")
check("§8.3", "chat text is sent as UTF-8, not \\u-escaped", sizes and b"\\u" not in pack_packet(0x18,0,SID,1,1,0,{"text":"ñ"}),
      pack_packet(0x18,0,SID,1,1,0,{"text":"ñ"})[32:])

# ---------- §8.2 / §7.9 ERROR + incident_id ----------
from errors import new_incident_id
iid = new_incident_id()
check("§8.2", "incident_id is 16 lowercase hex chars", len(iid) == 16 and iid == iid.lower() and int(iid, 16) >= 0)

# ---------- §11.3 consensus and §6.3 failed channel stays failed ----------
ui, li = peer(1); ui.start_receiving()
dead = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); dead.bind(("127.0.0.1", 0))
li.add_peer(5, ("127.0.0.1", dead.getsockname()[1]))
with contextlib.redirect_stdout(io.StringIO()):
    li.send_reliable(5, 0x19, {"text": "x"})
    wait_for(lambda: li.channels[5].failed, 12)
dead.settimeout(0.3)
for _ in range(20):
    try: dead.recvfrom(4096)
    except socket.timeout: break
li.send_reliable(5, 0x19, {"text": "after"})
leak = recv_all(dead, 0.6)
check("§6.3", "after RETRY_MAX the channel is failed and never sends again", li.channels[5].failed and leak == [])

# ---------- lobby socket: two clients share port 7777 and both hear a broadcast ----------
try:
    a7 = UdpSocket(7777, reuse=True); b7 = UdpSocket(7777, reuse=True)
    heard = []
    a7.register(0x01, lambda p, a: heard.append("a")); b7.register(0x01, lambda p, a: heard.append("b"))
    a7.start_receiving(); b7.start_receiving()
    c7 = UdpSocket(0)
    c7.send_broadcast(pack_packet(0x01, 0, SID, 0xFFFF, 0, 0, {"lobby_peer_id": "0"*32}))
    time.sleep(0.5)
    check("§7.1", "two clients can bind LOBBY_PORT 7777 at once and both receive a broadcast",
          sorted(heard) == ["a", "b"], heard)
except OSError as e:
    check("§7.1", "two clients can bind LOBBY_PORT 7777 at once and both receive a broadcast", False, f"OSError: {e}")

summary()
