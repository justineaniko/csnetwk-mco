"""test_errors.py - checks errors.py (ERROR broadcast + log). Run: python3 test_errors.py"""
import io, time, contextlib
from net import UdpSocket
from reliable import ReliableLayer
from errors import ErrorReporter, new_incident_id

S = b"T" * 16
peers = {}
for pid in (1, 2, 3):
    u = UdpSocket(0); l = ReliableLayer(u, pid, S); e = ErrorReporter(l); u.start_receiving()
    peers[pid] = (u, l, e)
for a in peers:
    for b in peers:
        if a != b:
            peers[a][1].add_peer(b, ("127.0.0.1", peers[b][0].port))

ok_all = True
def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print("PASS" if cond else "FAIL", "-", name, detail)

heard = []
peers[3][2].listeners.append(lambda pkt: heard.append(pkt["payload"]["code"]))

iid = new_incident_id()
with contextlib.redirect_stdout(io.StringIO()):
    peers[1][2].send_error("SCORE_MISMATCH", 2, "total does not add up")
    peers[1][2].send_error("TIMEOUT", 2, "no RESOURCE_OFFER", incident_id=iid)
    time.sleep(1)

e2, e3 = peers[2][2], peers[3][2]
check("incident_id is 16 lowercase hex chars", len(iid) == 16 and all(c in "0123456789abcdef" for c in iid))
check("both peers received both errors", len(e2.log) == 2 and len(e3.log) == 2)
first = e2.log[0][2]
check("payload has code, offending_peer, detail", first == {"code": "SCORE_MISMATCH", "offending_peer": 2, "detail": "total does not add up"}, str(first))
check("incident_id only included when given", "incident_id" not in first and e2.log[1][2].get("incident_id") == iid)
check("sender logs what it sent", len(peers[1][2].log) == 2 and peers[1][2].log[0][0] == "SENT")
check("listeners are called for each ERROR", heard == ["SCORE_MISMATCH", "TIMEOUT"], str(heard))
try:
    with contextlib.redirect_stdout(io.StringIO()):
        peers[1][2].send_error("NOT_A_CODE", 2, "x")
    check("unknown code is rejected", False)
except ValueError:
    check("unknown code is rejected", True)
print("\nALL PASSED" if ok_all else "\nSOME FAILED")
