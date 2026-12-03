from enum import Enum

MIN_PLAYERS = 3
MAX_PLAYERS = 7
LOBBY_PORT = 7777
LOBBY_SENTINEL_PEER_ID = 0xFFFF

# default timeouts and retry parameters (in seconds)
T_ACK_DELAY = 0.05
RTO_INIT = 0.2
RTO_MAX = 3.2
RETRY_MAX = 6
T_JOIN_TIMEOUT = 10.0
T_SEED_TIMEOUT = 10.0
T_TURN_TIMEOUT = 8.0
T_RESOURCE_TIMEOUT = 5.0
T_SCORE_TIMEOUT = 10.0
T_LOBBY_ANNOUNCE_INTERVAL = 2.0
T_LOBBY_STALE = 6.0
T_LOBBY_QUIET = 3.0
T_LOBBY_TIMEOUT = 120.0


class MsgType(int, Enum):
    LOBBY_PRESENCE = 0x01
    LOBBY_LEAVE = 0x02
    LOBBY_START_VOTE = 0x03
    LOBBY_START_ACK = 0x04
    HELLO = 0x05
    HELLO_ACK = 0x06
    SEED_COMMIT = 0x07
    SEED_REVEAL = 0x08
    RING_CONFIRM = 0x09
    CARD_COMMIT = 0x0A
    CARD_REVEAL = 0x0B
    ACTION_ANNOUNCE = 0x0C
    HAND_PASS = 0x0D
    RESOURCE_QUERY = 0x0E
    RESOURCE_OFFER = 0x0F
    RESOURCE_BUY = 0x10
    AGE_END = 0x11
    SCORE_REPORT = 0x12
    GAME_END = 0x13
    ERROR = 0x14
    PING = 0x15
    PONG = 0x16
    DISCONNECT = 0x17
    DIRECT_MESSAGE = 0x18
    GROUP_MESSAGE = 0x19

class ErrorCode(str, Enum):
    COMMITMENT_MISMATCH = "COMMITMENT_MISMATCH"
    RING_MISMATCH = "RING_MISMATCH"
    AGE_MISMATCH = "AGE_MISMATCH"
    SCORE_MISMATCH = "SCORE_MISMATCH"
    MALFORMED_MESSAGE = "MALFORMED_MESSAGE"
    OUT_OF_PHASE = "OUT_OF_PHASE"
    TIMEOUT = "TIMEOUT"


class DisconnectReason(str, Enum):
    USER_QUIT = "USER_QUIT"
    QUORUM_LOST = "QUORUM_LOST"
    PROTOCOL_VIOLATION = "PROTOCOL_VIOLATION"
    TIMEOUT = "TIMEOUT"


class PeerState(str, Enum):
    IDLE = "IDLE"
    LOBBY_SEARCHING = "LOBBY_SEARCHING"
    INIT = "INIT"
    DISCOVERING = "DISCOVERING"
    SEEDING = "SEEDING"
    DEALT = "DEALT"
    AGE_END = "AGE_END"
    SCORING = "SCORING"
    DONE = "DONE"
    ABORTED = "ABORTED"


# 7 official wonders from the 7 Wonders board game, with their names as used in the game implementation
WONDER_BOARDS = [
    "The Colossus of Rhodes",
    "The Lighthouse of Alexandria",
    "The Temple of Artemis in Ephesus",
    "The Hanging Gardens of Babylon",
    "The Statue of Zeus in Olympia",
    "The Pyramids of Giza",
    "The Mausoleum of Halicarnassus",
]

GUILD_CARDS = [
    "Workers Guild",
    "Craftsmens Guild",
    "Traders Guild",
    "Philosophers Guild",
    "Spies Guild",
    "Magistrates Guild",
    "Shipowners Guild",
    "Scientists Guild",
    "Builders Guild",
    "Strategists Guild",
]