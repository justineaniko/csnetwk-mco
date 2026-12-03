import struct
import json

HEADER_FORMAT = "!BBBB16sHHII"
HEADER_SIZE = struct.calcsize(HEADER_FORMAT)

def pack_packet(ptype, flags, session_id, sender_id, seq, ack, payload):
    payload_bytes = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    header = struct.pack(HEADER_FORMAT, 1, ptype, flags, 0, session_id, sender_id, len(payload_bytes), seq, ack)
    return header + payload_bytes

def unpack_packet(data):
    if len(data) < HEADER_SIZE:
        return None
    header = struct.unpack(HEADER_FORMAT, data[:HEADER_SIZE])
    if header[0] != 1:
        return None
    payload_bytes = data[HEADER_SIZE:HEADER_SIZE + header[6]]
    try:
        payload = json.loads(payload_bytes.decode('utf-8')) if payload_bytes else {}
    except ValueError:
        return None    
    return {
        'ptype': header[1],
        'flags': header[2],
        'session_id': header[4],
        'sender_id': header[5],
        'payload_length': header[6],
        'seq': header[7],
        'ack': header[8],
        'payload': payload
    }

TYPE_NAMES = {
    0x00: "ACK",
    0x01: "LOBBY_PRESENCE", 0x02: "LOBBY_LEAVE", 0x03: "LOBBY_START_VOTE",
    0x04: "LOBBY_START_ACK", 0x05: "HELLO", 0x06: "HELLO_ACK",
    0x07: "SEED_COMMIT", 0x08: "SEED_REVEAL", 0x09: "RING_CONFIRM",
    0x0A: "CARD_COMMIT", 0x0B: "CARD_REVEAL", 0x0C: "ACTION_ANNOUNCE",
    0x0D: "HAND_PASS", 0x0E: "RESOURCE_QUERY", 0x0F: "RESOURCE_OFFER",
    0x10: "RESOURCE_BUY", 0x11: "AGE_END", 0x12: "SCORE_REPORT",
    0x13: "GAME_END", 0x14: "ERROR", 0x15: "PING", 0x16: "PONG",
    0x17: "DISCONNECT", 0x18: "DIRECT_MESSAGE", 0x19: "GROUP_MESSAGE",
}