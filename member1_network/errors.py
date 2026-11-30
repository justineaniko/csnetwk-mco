import secrets

ERROR = 0x14
ERROR_CODES = {"COMMITMENT_MISMATCH", "RING_MISMATCH", "AGE_MISMATCH",
               "SCORE_MISMATCH", "MALFORMED_MESSAGE", "OUT_OF_PHASE", "TIMEOUT"}

def new_incident_id():
    return secrets.token_hex(8)   # 64 random bits as 16 hex chars, per §8.2

class ErrorReporter:
    def __init__(self, layer):
        self.layer = layer
        self.log = []         # every ERROR sent or received
        self.listeners = []   # functions to call when an ERROR arrives (6d uses this)
        layer.register(ERROR, self.on_error)

    def send_error(self, code, offending_peer, detail, incident_id=None):
        if code not in ERROR_CODES:                                 
            raise ValueError("unknown error code: " + code)
        payload = {"code": code, "offending_peer": offending_peer, "detail": detail}   # (b)
        if incident_id is not None:
            payload["incident_id"] = incident_id
        self.layer.broadcast_reliable(ERROR, payload)                                       
        self.log.append(("SENT", payload))
        print("[ERROR SENT]", payload)

    def on_error(self, pkt, addr):
        self.log.append(("RECV", pkt["sender_id"], pkt["payload"]))
        print("[ERROR from", pkt["sender_id"], "]", pkt["payload"])
        for listener in self.listeners:
            listener(pkt)                                 