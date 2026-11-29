# Member 1 - Network Core (7WD over UDP)

## Files
1. `packet.py`: 32-byte 7WD header + JSON payload (RFC 7WD-1 §5). `pack_packet()` / `unpack_packet()`, plus `TYPE_NAMES`.
2. `net.py`: `UdpSocket` - UDP socket, background receive thread, broadcast send, verbose packet logging.
3. `reliable.py`: `ReliableLayer` - per-peer seq/ack, retransmit with backoff, dedup, in-order delivery (§6).
4. `test_reliable.py`: standalone tests (localhost only). Run `python3 test_reliable.py`; all should PASS.

Coming next: chat (DIRECT_MESSAGE / GROUP_MESSAGE), PING/PONG, ERROR, disconnect consensus.

## How to use it

```python
from net import UdpSocket
from reliable import ReliableLayer

# 1. Game socket on any free port (0 = OS picks). verbose=True prints every packet.
udp = UdpSocket(0, verbose=True)
my_port = udp.port            # advertise this in LOBBY_PRESENCE "port"

# 2. Reliable layer. my_id = manifest peer_id (int, 1..k). session_id = 16 raw bytes:
#    hashlib.sha256(room_code.encode()).digest()[:16]
layer = ReliableLayer(udp, my_id, session_id)

# 3. Register a handler per message type BEFORE starting to receive.
#    Handlers get (pkt, addr). pkt is a dict:
#    {"ptype", "flags", "session_id", "sender_id", "payload_length", "seq", "ack", "payload"}
def on_card_commit(pkt, addr):
    print(pkt["sender_id"], pkt["payload"]["commitment"])
layer.register(0x0A, on_card_commit)

# 4. Start the receive thread. ReliableLayer does NOT do this for you.
udp.start_receiving()

# 5. Add every other peer from the manifest (peer_id -> (host, port) from their LOBBY_PRESENCE).
layer.add_peer(2, ("192.168.1.20", 50123))

# 6. Send.
layer.send_reliable(2, 0x0D, {"age": 1, "turn": 1, "cards": [...]})   # directed (e.g. HAND_PASS)
layer.broadcast_reliable(0x0A, {"age": 1, "turn": 1, "commitment": "..."})  # to all peers
```

## Rules to know
- Handlers run on the receive thread. They MAY call `send_reliable` / `broadcast_reliable` (tested, no deadlock).
- Messages from one peer are delivered in order, exactly once. A message still waiting for an ACK blocks later messages to that same peer (stop-and-wait, window = 1).
- If a peer never ACKs, its channel fails after 6 timeouts (~9.4 s) and stops sending: `layer.channels[peer_id].failed == True`. Per §6.3 this does NOT by itself mark the peer DISCONNECTED; that is the consensus step (coming).
- Peer ids are ints on the wire (2-byte header field). If your code uses strings like `"peer_1"`, convert at the boundary.
- Lobby traffic (port 7777, sender id 0xFFFF, unreliable) does NOT go through `ReliableLayer`. Use a separate `UdpSocket(7777, reuse=True)` with `register()` + `send_broadcast()` directly.
- Payloads are plain dicts and are JSON-encoded for you. Field names must match §8.3 exactly (e.g. SCORE_REPORT is flat: `military`, `treasury`, ..., `total`; card ids are the exact card-name strings like `"Clay Pit"`).
