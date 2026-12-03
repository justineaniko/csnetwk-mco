import io, time, contextlib
from common import check, summary
from net import UdpSocket
from reliable import ReliableLayer
from ping import Pinger
from errors import ErrorReporter
from consensus import Consensus
from chat import Chat
SID = b"T"*16
P = {}
for pid in (1, 2):
    u = UdpSocket(0); l = ReliableLayer(u, pid, SID); e = ErrorReporter(l)
    c = Consensus(l, Pinger(l), e); ch = Chat(l); u.start_receiving(); P[pid] = (u, l, e, c, ch)
P[1][1].add_peer(2, ("127.0.0.1", P[2][0].port)); P[2][1].add_peer(1, ("127.0.0.1", P[1][0].port))
got = []
P[2][1].register(0x19, lambda p, a: got.append(p["payload"]["text"]))
buf = io.StringIO()
with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
    # exactly what Member 4's query_neighbor_with_retry broadcasts
    P[1][1].broadcast_reliable(0x14, {"code": "TIMEOUT", "incident_id": "ab"*8, "offender_seat": 0, "age": 1, "turn": 2})
    time.sleep(0.5)
    P[1][1].broadcast_reliable(0x19, {"text": "still alive?"})
    time.sleep(1.0)
check("robustness", "peer 2 still receives messages after an ERROR without 'offending_peer'",
      got == ["still alive?"], f"got {got}; traceback seen: {'KeyError' in buf.getvalue()}")
print([l for l in buf.getvalue().splitlines() if "Error" in l][:3])
summary()
import os; os._exit(0)
