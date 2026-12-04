import threading
import time
from errors import new_incident_id 

DISCONNECT_MESSAGES = 0x17
T_RESOURCE_TIMEOUT = 5.0
class Consensus:
    def __init__(self, layer, pinger, reporter):
        self.layer = layer
        self.pinger = pinger
        self.reporter = reporter
        self.disconnected = set()
        self.listeners = []
        self.votes = {}
        self.targets = {}
        layer.register(DISCONNECT_MESSAGES, self.on_disconnect)
        layer.on_channel_failed = self.on_channel_failed
        self.reporter.listeners.append(self.on_error)

    def mark_disconnected(self, peer_id):
        if peer_id in self.disconnected:
            return 
        self.disconnected.add(peer_id) 
        self.layer.channels[peer_id].failed = True
        print("[DISCONNECTED] peer", peer_id)
        for listener in self.listeners:
            listener(peer_id)
    

    def quit(self, reason="USER_QUIT"):
        for peer_id in self.layer.channels:
            self.layer.send_unreliable(peer_id, DISCONNECT_MESSAGES, {"reason": reason})
    
    def on_disconnect(self, pkt, addr):
        self.mark_disconnected(pkt["sender_id"])

    def live_peers(self):
        live = []
        for peer_id in self.layer.channels:
            if peer_id not in self.disconnected:
                live.append(peer_id)
        return live

    def record_vote(self, incident_id, voter, target):
        if incident_id not in self.votes:
            self.votes[incident_id] = set()
            self.targets[incident_id] = target
        self.votes[incident_id].add(voter)

    def check_votes(self, incident_id):
        target = self.targets[incident_id]
        needed = set()
        for live_peer in self.live_peers():
            if live_peer != target:
                needed.add(live_peer)
        needed.add(self.layer.my_id)
        if needed <= self.votes[incident_id]:
            self.mark_disconnected(target)

    def start_incident(self, peer_id):
        if peer_id in self.disconnected:
            return
        incident_id = new_incident_id()
        self.record_vote(incident_id, self.layer.my_id, peer_id)
        self.reporter.send_error("TIMEOUT", self.reporter.to_seat(peer_id), "no response", incident_id = incident_id)
        self.check_votes(incident_id)

    def on_channel_failed(self, peer_id):
        self.start_incident(peer_id)

    def on_error(self, pkt):
        payload = pkt["payload"]
        if payload.get("code") != "TIMEOUT" or "incident_id" not in payload:
            return
        incident_id = payload["incident_id"]
        target = payload.get("offending_peer")
        if target is None:
            return
        target = self.reporter.to_peer(target)
        voter = pkt["sender_id"]
        if target in self.disconnected or target == self.layer.my_id:
            return
        first_time = incident_id not in self.votes
        self.record_vote(incident_id, voter, target)
        if first_time:
            self.ping_check(incident_id, target, 1)
        self.check_votes(incident_id)

    def ping_check(self, incident_id, target, attempt):
        start = time.time()
        self.pinger.ping(target)
        threading.Timer(T_RESOURCE_TIMEOUT, self.after_ping,
                        args=(incident_id, target, attempt, start)).start()

    def after_ping(self, incident_id, target, attempt, start):
        if target in self.disconnected:
            return
        if self.pinger.last_pong.get(target, 0) > start:
            return
        if attempt == 1:
            self.ping_check(incident_id, target, 2)
            return
        self.record_vote(incident_id, self.layer.my_id, target)
        self.reporter.send_error("TIMEOUT", self.reporter.to_seat(target), "no response", incident_id=incident_id)
        self.check_votes(incident_id)