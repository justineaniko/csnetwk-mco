import time
import threading
import struct
from packet import pack_packet, HEADER_FORMAT, HEADER_SIZE, TYPE_NAMES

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
        self.base_rto = RTO_INIT   # seeded from measured RTT (PING/PONG), section 10
        self.srtt = None
        self.rttvar = 0.0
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
        self.on_malformed = None   # function(peer_id, detail), set by ErrorReporter
        udp.on_receive = self.on_packet
        udp.on_malformed = self.on_bad_packet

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

    def update_rto(self, peer_id, rtt):
        # Same idea as TCP (RFC 6298): smoothed RTT + 4 x variation, kept between 0.1 s and RTO_MAX
        with self.lock:
            channel = self.channels.get(peer_id)
            if channel is None:
                return
            if channel.srtt is None:
                channel.srtt = rtt
                channel.rttvar = rtt / 2
            else:
                channel.rttvar = 0.75 * channel.rttvar + 0.25 * abs(channel.srtt - rtt)
                channel.srtt = 0.875 * channel.srtt + 0.125 * rtt
            channel.base_rto = min(max(channel.srtt + 4 * channel.rttvar, 0.1), RTO_MAX)
            if channel.pending is None:
                channel.rto = channel.base_rto

    def report_malformed(self, peer_id, detail):
        print("[malformed]", "peer", peer_id, detail)
        if self.on_malformed:
            self.on_malformed(peer_id, detail)

    def on_bad_packet(self, data, addr):
        # Header is fine but the JSON payload isn't: ACK it (so it isn't resent) and report it once
        try:
            header = struct.unpack(HEADER_FORMAT, data[:HEADER_SIZE])
        except struct.error:
            return
        ptype, session_id, sender, seq = header[1], header[4], header[5], header[7]
        with self.lock:
            channel = self.channels.get(sender)
            if session_id != self.session_id or channel is None:
                return
            if ptype not in UNRELIABLE:
                if seq != channel.expected:
                    return
                channel.last_delivered = seq
                channel.expected += 1
                self.send_ack(channel)
        self.report_malformed(sender, TYPE_NAMES.get(ptype, hex(ptype)) + ": payload is not valid JSON")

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
                    channel.rto = channel.base_rto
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
            name = TYPE_NAMES.get(p["ptype"], hex(p["ptype"]))
            if handler is None and p["ptype"] not in TYPE_NAMES:
                self.report_malformed(p["sender_id"], "unknown message type " + name)
                continue
            if not isinstance(p["payload"], dict):
                self.report_malformed(p["sender_id"], name + ": payload is not a JSON object")
                continue
            if handler:
                try:
                    handler(p, addr)
                except KeyError as e:   # a required field is missing from the payload
                    self.report_malformed(p["sender_id"], name + ": missing field " + str(e))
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