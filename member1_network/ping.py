import time

PING = 0x15
PONG = 0x16

def now_ms():
    return int(time.time() * 1000)

class Pinger:
    def __init__(self, layer):
        self.layer = layer
        self.rtt = {}         
        self.last_pong = {}   
        layer.register(PING, self.on_ping)
        layer.register(PONG, self.on_pong)

    def ping(self, peer_id):
        self.layer.send_unreliable(peer_id, PING, {"sent_at_ms": now_ms()})

    def on_ping(self, pkt, addr):
        self.layer.send_unreliable(pkt["sender_id"], PONG, {"echo_sent_at_ms": pkt["payload"]["sent_at_ms"]})

    def on_pong(self, pkt, addr):
        peer = pkt["sender_id"]
        rtt = (now_ms() - pkt["payload"]["echo_sent_at_ms"]) / 1000
        self.rtt[peer] = rtt
        self.last_pong[peer] = time.time()
