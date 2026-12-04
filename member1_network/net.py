import socket
import threading
from packet import pack_packet, unpack_packet, TYPE_NAMES

class UdpSocket:
    def __init__(self, port = 0, verbose = False, reuse = False):
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            if reuse:
                self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                if hasattr(socket, "SO_REUSEPORT"):
                     self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            self.sock.bind(("0.0.0.0", port))
            self.port = self.sock.getsockname()[1]
            self.verbose = verbose
            self.handlers = {}
            self.on_receive = None
            self.on_malformed = None   # function(data, addr) for a good header with a bad payload
            self.hidden = set()

    def send_to(self, addr, data):
        self.log("SEND", unpack_packet(data), addr)
        self.sock.sendto(data, addr)

    def send_broadcast(self, data, port=7777):
        addr = ("255.255.255.255", port)
        self.log("BCAST", unpack_packet(data), addr)
        self.sock.sendto(data, addr)

    def start_receiving(self):
        def loop():
             while True:
                  try:
                       data, addr = self.sock.recvfrom(2048)
                  except ConnectionResetError:
                       continue          # Windows: an earlier send hit a closed port
                  except OSError:
                       break             # socket was closed
                  pkt = unpack_packet(data)
                  if pkt is None:
                       if self.on_malformed:
                            self.on_malformed(data, addr)
                       continue
                  self.log("RECV", pkt, addr)
                  try:
                       if self.on_receive:
                            self.on_receive(pkt, addr)
                            continue
                       handler = self.handlers.get(pkt["ptype"])
                       if handler:
                            handler(pkt, addr)
                  except Exception as e:
                       print("[handler error]", type(e).__name__, e)
        threading.Thread(target=loop, daemon=True).start()

    def register(self, ptype, handler):
        self.handlers[ptype] = handler

    def log(self, direction, pkt, addr):
        if not self.verbose or pkt is None or pkt["ptype"] in self.hidden:
            return
        name = TYPE_NAMES.get(pkt["ptype"], "UNKNOWN")
        print(direction, name, "addr=", addr, "sender=", pkt["sender_id"], "seq=", pkt["seq"], "ack=", pkt["ack"], pkt["payload"])