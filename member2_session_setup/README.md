# Member 2 - Session Setup (Lobby, Liveness & Randomness Ceremony)

## Files
1. `constants.py`: Protocol constants, default timers (RFC 7WD-1 §10), message types (§8.1), error/disconnect enums (§8.2), peer states (§9), and reference boards/guilds (Appendix A).
2. `state_machine.py`: `PeerStateMachine` - validates peer state transitions (`IDLE` -> `LOBBY_SEARCHING` -> `INIT` -> `DISCOVERING` -> `SEEDING` -> `DEALT` ... -> `DONE` / `ABORTED`).
3. `lobby.py`: `LobbyManager` - derives `session_id` (`SHA256(room_code)[:16]`), maintains the local Lobby Roster (`LOBBY_PRESENCE`, `LOBBY_LEAVE`, stale pruning), handles `LOBBY_START_VOTE` / `LOBBY_START_ACK` (`T_LOBBY_QUIET`, re-proposals, `T_LOBBY_TIMEOUT`), and builds the deterministic Session Manifest (`peer_id` `1..k`).
4. `ceremony.py`: `RandomnessCeremony` & `SeededPRNG` - handles `SEED_COMMIT` / `SEED_REVEAL`, verifies commitments (`COMMITMENT_MISMATCH`), computes the shared seed, derives ring order, wonders/sides, guilds, and Age hands/decks, and verifies `RING_CONFIRM`.
5. `session_manager.py`: `SessionSetupManager` - coordinates lobby traffic over `UdpSocket(7777, reuse=True)` and game setup messages (`HELLO`, `HELLO_ACK`, `SEED_COMMIT`, `SEED_REVEAL`, `RING_CONFIRM`) over `ReliableLayer`.

## How to use it

```python
from net import UdpSocket
from reliable import ReliableLayer
from session.session_manager import SessionSetupManager

# 1. Lobby socket (port 7777, reuse=True) and game socket (ephemeral port).
#    Set verbose=True on both to print all sent/received packets.
lobby_udp = UdpSocket(7777, verbose=True, reuse=True)
game_udp = UdpSocket(0, verbose=True, reuse=False)

# 2. Reliable layer (my_id updated once manifest is derived; session_id = 16 raw bytes).
session_id = b"\x00" * 16
reliable = ReliableLayer(game_udp, my_id=0, session_id=session_id)

# 3. Create SessionSetupManager and register handlers BEFORE starting receive threads.
mgr = SessionSetupManager(
    lobby_udp=lobby_udp,
    game_udp=game_udp,
    reliable_layer=reliable,
    room_code="cs-netwk-w3",
    display_name="Peer1",
    host="127.0.0.1",
    decks_by_age={1: [...], 2: [...], 3: [...]},
    verbose=True,
)
mgr.register_handlers()

# 4. Start receiving and begin lobby search.
lobby_udp.start_receiving()
game_udp.start_receiving()
mgr.start_seeking(run_background_tick=True)
```

## Rules to know
- Lobby traffic (`0x01`–`0x04`) uses `LOBBY_PORT` (`7777`) and sentinel `sender_id = 0xFFFF` directly on `UdpSocket`, bypassing `ReliableLayer`.
- `session_id` is passed as 16 raw bytes (`hashlib.sha256(room_code.encode()).digest()[:16]`).
- Manifest `peer_id` values (`1..k`) are assigned by sorting `lobby_peer_id` values ascending once `LOBBY_START_ACK` quorum is reached.
- `HELLO` / `HELLO_ACK` establishes each per-peer channel before `SEED_COMMIT` / `SEED_REVEAL` / `RING_CONFIRM` runs.
- Any `SEED_REVEAL` mismatch or `RING_CONFIRM` disagreement broadcasts `ERROR` (`COMMITMENT_MISMATCH` / `RING_MISMATCH`).