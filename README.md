# 7 Wonders Peer-to-Peer Game (RFC 7WD-1)

This repository contains the CSNETWK machine project of the group: a peer-to-peer implementation of the board game *7 Wonders* that runs over UDP and follows the RFC 7WD-1 specification. The program does not rely on a central server. Each player runs an identical peer, and all peers reach the same game state through the message exchanges defined in the specification.

## Group Members and Responsibilities

| Member | Component | Folder |
|---|---|---|
| Justine Major (Member 1) | Network core: packet format, reliable delivery, ping, error reporting, disconnect consensus | `member1_network/` |
| Paul Kebci (Member 2) | Session setup: lobby, HELLO round, seed ceremony, ring and wonder assignment | `member2_session_setup/` |
| Gael Castets (Member 3) | Rules engine: card database, resources and trading, military, scoring | `member3_rules_engine/` |
| Kristina Neyra (Member 4) | Draft engine: turn order, commit and reveal, action announcements, hand passing | `member4_draft_engine/` |

`main.py` connects the four components into a single runnable program.

## Requirements

- Python 3.10 or newer
- No external libraries; the program uses only the Python standard library
- All players must be on the same local network, or on the same computer

## Running the Program

A game requires a minimum of three players and supports up to seven.

### Option A: All players on one computer

Open one terminal window per player, go to the repository folder, and run one command in each window:

```bash
python3 main.py --room test --name P1 --host 127.0.0.1
python3 main.py --room test --name P2 --host 127.0.0.1
python3 main.py --room test --name P3 --host 127.0.0.1
```

The peers discover one another automatically, and the game begins after approximately five to ten seconds.

### Option B: Players on different computers

Each player runs the following command on their own computer, using the same room name and a different player name:

```bash
python3 main.py --room test --name YourName
```

It is worth mentioning that the `--host` option should be omitted in this case so that the program uses the network address of the computer. If the peers cannot find each other, the firewall should be set to allow incoming connections for Python. The two options cannot be mixed, since players who started with `--host 127.0.0.1` can only reach other players on the same computer.

### Command-Line Options

| Option | Description |
|---|---|
| `--room` | Name of the room; all players in one game must use the same value |
| `--name` | Display name of the player |
| `--host` | Address to bind to; use `127.0.0.1` when all players are on one computer |
| `--verbose` | Prints every packet sent and received, including ACKs and retransmissions |

## How to Play

On each turn, the player enters the number of a card in their hand followed by an action:

```
0 BUILD
3 WONDER_STAGE
2 DISCARD
```

The following commands are also available while choosing a card:

| Command | Description |
|---|---|
| `/status` | Shows the coins, shields, and buildings of every player |
| `/all <message>` | Sends a message to all players |
| `/dm <seat> <message>` | Sends a private message to the player in the given seat |
| `/quit` | Leaves the game |

The game consists of three Ages of six turns each. At the end of the game, every peer computes and exchanges its score, and the final score table is displayed once all reports agree.

## Project Structure

```
csnetwk-mco/
├── main.py                    Runs a full game by connecting all four components
├── FIXES.md                   Summary of the corrections made to each component
├── member1_network/           Network core and its tests
├── member2_session_setup/     Lobby and session setup
├── member3_rules_engine/      Card data, game rules, and scoring
├── member4_draft_engine/      Draft turn logic
└── conformance_tests/         Tests that check each component against the specification
```

## Testing

Each component includes its own tests. In addition, the `conformance_tests/` folder checks every component against the specification. The conformance tests may be run from the repository folder with the following command:

```bash
for t in conformance_tests/test_m*.py; do python3 $t | tail -1; done
```

Each line of the output should end in `passed`. The program was also tested through complete games with three, four, five, and seven players, including cases where a player quits or loses connection in the middle of a game. In all cases, every remaining player arrived at an identical final score table.

## Known Limitations

- The special abilities of Halicarnassus (building from the discard pile) and Babylon side B (playing the seventh card of an Age) are not implemented. The specification does not define a message for either ability, and Section 7.8 keeps discarded cards secret, so no peer is able to know the contents of the discard pile. Both wonders can still build their stages, and all other effects of those stages are counted.
- If a hand from a neighboring player does not arrive within eight seconds, the player keeps their current cards so that the game does not freeze. This situation only occurs when the connection of a neighbor has already failed.

## AI Declaration

- AI was used to help debug errors in the code, specifically recurring loops and minor runtime bugs.
- AI was used to help write the readme
