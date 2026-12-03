import time
import threading
from packet import pack_packet

RTO_INIT = 0.2
RTO_MAX = 3.2
RETRY_MAX = 6
UNRELIABLE = {0x15, 0x16, 0x17}

class Channel:
    def __init__(self, peer_id, addr):
        self.peer_id = peer_id
        self.addr = addr
        self.next_seq = 1     # next seq
        self.pending = None   # message waiting for an ACK
        self.queue = []       # messages waiting their turn
        self.rto = RTO_INIT
        self.retries = 0
        self.expected = 1     # next seq expected to receive
        self.last_delivered = 0
        self.failed = False
        self.buffer = {}

class ReliableLayer:
    def __init__(self, udp, my_id, session_id):
        self.udp = udp
        self.my_id = my_id
        self.session_id = session_id
        self.channels = {}
        self.lock = threading.Lock()
        self.handlers = {}
        self.on_channel_failed = None
        udp.on_receive = self.on_packet

        def loop():
             while True:
                  self.check_timeouts()
                  time.sleep(0.05)
        threading.Thread(target = loop, daemon = True).start()
        
    def add_peer(self, peer_id, addr):
        with self.lock:
            self.channels[peer_id] = Channel(peer_id, addr)


    def send_reliable(self, peer_id, ptype, payload):
        with self.lock:
            channel = self.channels[peer_id]
            channel.queue.append((ptype, payload))
            self.try_transmit(channel)

    def try_transmit(self, channel):
        if not channel.failed and channel.pending is None and channel.queue:
            ptype, payload = channel.queue.pop(0)
            seq = channel.next_seq
            channel.next_seq += 1
            data = pack_packet(ptype, 0, self.session_id, self.my_id, seq, channel.last_delivered, payload)
            self.udp.send_to(channel.addr, data)
            channel.pending = [seq, ptype, payload, time.time()]

    def check_timeouts(self):
        just_failed = []
        with self.lock:
            for channel in self.channels.values():
                if channel.failed or channel.pending is None:
                    continue
                seq, ptype, payload, sent_time = channel.pending
                if time.time() - sent_time <= channel.rto:
                    continue
                channel.retries += 1
                if channel.retries >= RETRY_MAX:
                    channel.failed = True
                    channel.pending = None
                    just_failed.append(channel.peer_id)
                    continue
                channel.rto = min(channel.rto * 2, RTO_MAX)
                data = pack_packet(ptype, 2, self.session_id, self.my_id, seq, channel.last_delivered, payload)
                self.udp.send_to(channel.addr, data)
                channel.pending[3] = time.time()
        
        for peer_id in just_failed:
            if self.on_channel_failed:
                self.on_channel_failed(peer_id)

    def register (self, ptype, handler):
        self.handlers[ptype] = handler

    def send_ack(self, channel):
        data = pack_packet(0, 1, self.session_id, self.my_id, 0, channel.last_delivered, {})
        self.udp.send_to(channel.addr, data)

    def on_packet(self, pkt, addr):
        to_deliver = []
        with self.lock: 
            if pkt["session_id"] != self.session_id:
                return
            channel = self.channels.get(pkt["sender_id"])
            if channel is None:
                return
            
            if pkt["flags"] & 1 and channel.pending is not None:
                if pkt["ack"] >= channel.pending[0]:
                    channel.pending = None
                    channel.rto = RTO_INIT
                    channel.retries = 0
                    self.try_transmit(channel)

            if pkt["ptype"] == 0:
                return

            if pkt["ptype"] in UNRELIABLE:
                to_deliver.append(pkt)
            else:
                seq = pkt["seq"]
                if seq <= channel.last_delivered:
                    pass
                elif seq == channel.expected:
                    to_deliver.append(pkt)
                    channel.last_delivered = seq
                    channel.expected += 1 
                    while channel.expected in channel.buffer:
                        to_deliver.append(channel.buffer.pop(channel.expected))
                        channel.last_delivered = channel.expected
                        channel.expected += 1
                else:
                    channel.buffer[seq] = pkt
                self.send_ack(channel)
        for p in to_deliver:
            handler = self.handlers.get(p["ptype"])
            if handler:
                try:
                    handler(p, addr)
                except Exception as e:
                    print("[handler error]", type(e).__name__, e)

    def broadcast_reliable(self, ptype, payload):
        for peer_id in list(self.channels):
            if not self.channels[peer_id].failed:
                self.send_reliable(peer_id, ptype, payload)
    
    def send_unreliable(self, peer_id, ptype, payload):
        channel = self.channels[peer_id]
        data = pack_packet(ptype, 0, self.session_id, self.my_id, 0, 0, payload)
        self.udp.send_to(channel.addr, data)