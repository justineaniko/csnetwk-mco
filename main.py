"""
main.py - runs one 7WD game, gluing the four members' parts together.

    python3 main.py --room cs-netwk-w3 --name Justine
    python3 main.py --room test --name P1 --host 127.0.0.1      # several players on one computer
    python3 main.py --room test --name P1 --verbose              # print every packet

Flow:
  1. Member 2: lobby on UDP 7777, HELLO, seed ceremony  -> seats, wonders, hands
  2. Member 1: reliable layer + chat, PING, ERROR, disconnect consensus
  3. Member 3: rules engine (coins, buildings, trading prices, military, scoring)
  4. Member 4: draft turns (commit / reveal / trade / announce / pass) for 3 Ages
  5. End: AGE_END after each Age, SCORE_REPORT and GAME_END at the end

While choosing a card you can also type:
  /all <text>        group chat
  /dm <seat> <text>  direct message to a seat
  /status            show every player's coins and buildings
  /quit              leave the game (sends DISCONNECT)
"""
import argparse
import builtins
import collections
import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
for sub in ("", "member1_network", "member3_rules_engine", "member4_draft_engine"):
    path = os.path.join(ROOT, sub)
    if path not in sys.path:
        sys.path.insert(0, path)

from net import UdpSocket                                             # Member 1
from reliable import ReliableLayer
from chat import Chat
from ping import Pinger
from errors import ErrorReporter
from consensus import Consensus
from member2_session_setup.session_manager import SessionSetupManager  # Member 2
from member2_session_setup.constants import PeerState
import cards_db                                                       # Member 3
from rules_engine import GameRulesEngine
from scoring import EndGameConsensusManager
import draft_engine                                                   # Member 4

MSG_TYPES = {"CARD_COMMIT": 0x0A, "CARD_REVEAL": 0x0B, "ACTION_ANNOUNCE": 0x0C, "HAND_PASS": 0x0D,
             "RESOURCE_QUERY": 0x0E, "RESOURCE_OFFER": 0x0F, "RESOURCE_BUY": 0x10,
             "AGE_END": 0x11, "SCORE_REPORT": 0x12, "GAME_END": 0x13, "ERROR": 0x14}
QUEUED = ("CARD_COMMIT", "CARD_REVEAL", "ACTION_ANNOUNCE", "HAND_PASS", "RESOURCE_OFFER", "GAME_END")
TURN_MESSAGES = ("CARD_COMMIT", "CARD_REVEAL", "ACTION_ANNOUNCE", "HAND_PASS")   # carry age + turn
SETUP_TIMEOUT = 180            # seconds to wait for the lobby + seed ceremony
MISSED_BARRIERS_LIMIT = 2      # §11.3: two consecutive missed T_TURN_TIMEOUT barriers -> DISCONNECTED
PLACEHOLDER_CARD = next(iter(cards_db.CARDS))   # stands in for hidden DISCARD / WONDER_STAGE cards


def guess_lan_ip():
    """The address other computers on the LAN can reach us at (no packets are sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class LazyDecks(dict):
    """decks_by_age for Member 2. The player count k is only known once the HELLO round
    ends, so each Age's deck (Member 3's build_age_deck) is built when Member 2 asks."""
    def __init__(self, get_k):
        super().__init__()
        self.get_k = get_k

    def get(self, age, default=None):
        return cards_db.build_age_deck(age, self.get_k())


def card_id(age, name):
    """Card name from the wire -> Member 3's id, or None if unknown."""
    try:
        return cards_db.card_id_from_name(name, age)
    except ValueError:
        return None


# ---------------------------------------------------------------- network adapter for Member 4

class GameNet:
    """The send / broadcast / wait_for / wait_for_all API that draft_engine.py expects,
    built on Member 1's ReliableLayer. Member 4 talks in seats and message names;
    Member 1 talks in peer ids and type numbers."""

    def __init__(self, layer):
        # Created BEFORE setup starts, so game messages from players who reach DEALT
        # a moment earlier than us are kept instead of dropped.
        self.layer = layer
        self.my_seat = None
        self.seat_to_peer, self.peer_to_seat = {}, {}
        self.game = None
        self.inbox = collections.defaultdict(list)  # name -> [(peer_id, payload)]
        self.cv = threading.Condition()
        self.my_announce = None
        self.pending_turn = None                    # this turn's announcements, not yet applied
        self.gone = set()                           # seats marked DISCONNECTED (Member 4 reads this)
        self.misses = collections.Counter()         # consecutive missed CARD_COMMIT barriers per seat
        self.current = None                         # (age, turn) we're playing; set by our CARD_COMMIT
        for name in QUEUED:
            layer.register(MSG_TYPES[name], lambda pkt, addr, name=name: self._receive(name, pkt))
        layer.register(MSG_TYPES["RESOURCE_QUERY"], self._on_resource_query)
        layer.register(MSG_TYPES["RESOURCE_BUY"], lambda pkt, addr: None)  # coins are settled by Member 3's engine

    def attach(self, my_seat, seat_to_peer, game):
        with self.cv:
            self.my_seat = my_seat
            self.seat_to_peer = dict(seat_to_peer)
            self.peer_to_seat = {p: s for s, p in seat_to_peer.items()}
            self.game = game

    def _receive(self, name, pkt):
        with self.cv:
            self.inbox[name].append((pkt["sender_id"], pkt["payload"]))
            self.cv.notify_all()

    def _on_resource_query(self, pkt, addr):
        """We are the seller: reply with what we can supply and the buyer's price (§7.9)."""
        if not self.game:
            return
        buyer_seat = self.peer_to_seat.get(pkt["sender_id"])
        resource = pkt["payload"].get("resource")
        qty, price = self.game.engine.resource_offer(self.my_seat, buyer_seat, resource)
        offer = draft_engine.handle_resource_query(pkt["payload"], qty, price)
        self.layer.send_reliable(pkt["sender_id"], MSG_TYPES["RESOURCE_OFFER"], offer)

    def peer_left(self, peer_id):
        with self.cv:
            seat = self.peer_to_seat.get(peer_id)
            if seat is not None:
                self.gone.add(seat)
            self.cv.notify_all()

    def report_timeout(self, seat):
        """A neighbour didn't answer RESOURCE_QUERY twice: start the disconnect vote (§7.9)."""
        self.game.consensus.start_incident(self.seat_to_peer[seat])

    # ---- the API draft_engine.py calls
    def send(self, seat, name, payload):
        self.layer.send_reliable(self.seat_to_peer[seat], MSG_TYPES[name], payload)

    def broadcast(self, name, payload):
        if name == "CARD_COMMIT":
            self.current = (payload["age"], payload["turn"])
        if name == "ACTION_ANNOUNCE":
            self.my_announce = payload
        self.layer.broadcast_reliable(MSG_TYPES[name], payload)

    def _take(self, name, peer):
        """Pop the queued `name` message from `peer` for the current (age, turn).
        Messages from earlier turns are stale (the turn moved on without them) and dropped;
        later ones stay queued. Caller holds self.cv."""
        queue = self.inbox[name]
        for i in range(len(queue) - 1, -1, -1):
            p, payload = queue[i]
            key = (payload.get("age"), payload.get("turn"))
            if name in TURN_MESSAGES and self.current and None not in key and key < self.current:
                del queue[i]                      # stale: from a turn we already finished
        for i, (p, payload) in enumerate(queue):
            if p != peer:
                continue
            key = (payload.get("age"), payload.get("turn"))
            if name in TURN_MESSAGES and self.current and key != self.current:
                continue
            return queue.pop(i)[1]
        return None

    def _live_replacement(self, seat):
        """If `seat` left, the next live seat further round the ring in the same direction (§11.3)."""
        k = len(self.seat_to_peer)
        step = -1 if seat == (self.my_seat - 1) % k else 1
        while seat in self.gone and seat != self.my_seat:
            seat = (seat + step) % k
        return seat

    def wait_for(self, seat, name, timeout=None):
        if name == "HAND_PASS" and self.pending_turn is not None:
            # Member 4 has finished checking this turn's announcements: apply them now.
            turn, self.pending_turn = self.pending_turn, None
            self.game.apply_turn(turn)
        end = time.time() + (timeout or 30)
        with self.cv:
            while True:
                if name == "HAND_PASS" and seat in self.gone:
                    seat = self._live_replacement(seat)   # the neighbour left: take the hand from the next one
                    if seat == self.my_seat:
                        return None
                payload = self._take(name, self.seat_to_peer[seat])
                if payload is not None:
                    return payload
                left = end - time.time()
                if left <= 0 or (seat in self.gone and name != "HAND_PASS"):
                    return None
                self.cv.wait(left)

    def wait_for_all(self, name, timeout=None):
        end = time.time() + (timeout or 30)
        got = {}
        with self.cv:
            while True:
                others = [s for s in self.seat_to_peer if s != self.my_seat and s not in self.gone]
                for s in others:
                    if s not in got:
                        payload = self._take(name, self.seat_to_peer[s])
                        if payload is not None:
                            got[s] = payload
                if all(s in got for s in others):
                    break
                left = end - time.time()
                if left <= 0:
                    break
                self.cv.wait(left)
            missing = [s for s in self.seat_to_peer if s != self.my_seat and s not in self.gone and s not in got]
        if missing:
            print(f"\n[!] no {name} from seat(s) {missing} within {timeout:.0f}s")
        if name == "CARD_COMMIT":
            self._count_misses(got)
        if name == "ACTION_ANNOUNCE":
            # Member 4 checks these next; they're applied when it starts waiting for HAND_PASS.
            self.pending_turn = dict(got)
            self.pending_turn[self.my_seat] = self.my_announce
        return got

    def _count_misses(self, got):
        for s in list(self.seat_to_peer):
            if s == self.my_seat or s in self.gone:
                continue
            self.misses[s] = 0 if s in got else self.misses[s] + 1
            if self.misses[s] >= MISSED_BARRIERS_LIMIT:
                print(f"[!] seat {s} missed {MISSED_BARRIERS_LIMIT} turns in a row")
                self.game.consensus.mark_disconnected(self.seat_to_peer[s])


# ---------------------------------------------------------------- the game

class Game:
    def __init__(self, args):
        self.args = args
        self.host = args.host or guess_lan_ip()

        # ---- Member 1 + Member 2: sockets, reliable layer, session setup
        self.lobby_udp = UdpSocket(7777, verbose=args.verbose, reuse=True)
        self.game_udp = UdpSocket(0, verbose=args.verbose)
        self.layer = ReliableLayer(self.game_udp, 0, b"\x00" * 16)
        self.setup = SessionSetupManager(
            lobby_udp=self.lobby_udp, game_udp=self.game_udp, reliable_layer=self.layer,
            room_code=args.room, display_name=args.name, host=self.host,
            decks_by_age=LazyDecks(self._player_count), verbose=args.verbose)
        self.setup.register_handlers()

        # ---- Member 1: chat, ping, errors, disconnect consensus
        self.chat = Chat(self.layer)
        self.pinger = Pinger(self.layer)
        self.reporter = ErrorReporter(self.layer)
        self.consensus = Consensus(self.layer, self.pinger, self.reporter)
        self.consensus.listeners.append(self._peer_left)

        # ---- Member 4's game messages + end-of-Age / end-of-game reports, collected from the start
        self.net = GameNet(self.layer)
        self.age_end_reports = collections.defaultdict(dict)   # age -> {peer_id: payload}
        self.score_reports = {}                                # peer_id -> payload
        self.layer.register(MSG_TYPES["AGE_END"],
                            lambda pkt, addr: self.age_end_reports[pkt["payload"].get("age")].__setitem__(pkt["sender_id"], pkt["payload"]))
        self.layer.register(MSG_TYPES["SCORE_REPORT"],
                            lambda pkt, addr: self.score_reports.__setitem__(pkt["sender_id"], pkt["payload"]))

        self.lobby_udp.start_receiving()
        self.game_udp.start_receiving()

        self.age = 1
        self.turn = 1
        self.engine = None
        self.my_pick = (None, None)

    # -------- setup
    def _player_count(self):
        c = self.setup.ceremony
        return len(c.live_peer_ids) if c else 3

    def run_setup(self):
        print(f"Looking for players in room '{self.args.room}' as {self.args.name} "
              f"(reachable at {self.host}:{self.game_udp.port}) ...")
        self.setup.start_seeking()
        end = time.time() + SETUP_TIMEOUT
        last = None
        while time.time() < end:
            state = self.setup.sm.state
            if state != last:
                print(f"  setup: {state.value}")
                last = state
            if state == PeerState.DEALT:
                return True
            if state in (PeerState.ABORTED, PeerState.IDLE):
                print(f"Setup failed: {self.setup.sm.abort_reason or state.value}")
                return False
            time.sleep(0.05)
        print(f"Setup did not finish within {SETUP_TIMEOUT}s (stuck in {self.setup.sm.state.value}).")
        return False

    def build_table(self):
        d = self.setup.ceremony.derived_state
        self.k = len(d["ring_order"])
        self.my_seat = d["my_seat"]
        self.seat_to_peer = {seat: pid for seat, pid in enumerate(d["ring_order"])}
        self.hands = {age: d["hands_by_age"][age][self.my_seat] for age in (1, 2, 3)}
        self.peer_names = {seat: f"peer_{pid}" for seat, pid in self.seat_to_peer.items()}
        self.me = self.peer_names[self.my_seat]

        # Member 3: string ids in seat order, wonder ids instead of board names
        wonders = {self.peer_names[s]: (cards_db.wonder_id_from_name(w["board"]), w["side"])
                   for s, w in d["wonders_by_seat"].items()}
        self.engine = GameRulesEngine([self.peer_names[s] for s in range(self.k)], wonders)
        self.scores = EndGameConsensusManager(self.engine, self.me)
        self.net.attach(self.my_seat, self.seat_to_peer, self)

        print(f"\n=== Game ready: {self.k} players ===")
        for s in range(self.k):
            w = d["wonders_by_seat"][s]
            me = "  <- you" if s == self.my_seat else ""
            print(f"  seat {s}: peer {self.seat_to_peer[s]}  {w['board']} ({w['side']}){me}")

    # -------- Member 4 hooks
    def _can_afford(self, card_name):
        cid = card_id(self.age, card_name)
        if cid is None:
            print(f"  ({card_name} isn't in the card database, so it can only be discarded.)")
            return False
        ok, msg, _ = self.engine.validate_action(self.me, "BUILD_CARD", cid)
        if not ok:
            print(f"  {msg}")
        return ok

    def _pick(self, hand):
        self._show_status()
        while True:
            card, action = draft_engine.get_choice(hand, self._can_afford)
            if action == "WONDER_STAGE":
                ok, msg, _ = self.engine.validate_action(self.me, "BUILD_WONDER", PLACEHOLDER_CARD)
                if not ok:
                    print(f"  {msg}")
                    continue
            self.my_pick = (card, action)
            return card, action

    def _trade_plan(self, card_name, action):
        """Which resources to buy from which neighbour seat (Member 3 finds the cheapest split)."""
        plan = self.engine.trade_plan(self.me, action, card_name if action == "BUILD" else None)
        left = (self.my_seat - 1) % self.k
        right = (self.my_seat + 1) % self.k
        return [{"neighbor_seat": left if p["side"] == "LEFT" else right,
                 "resource": p["resource"], "quantity": p["qty"]} for p in plan]

    def _coin_cost(self, card_name):
        cid = card_id(self.age, card_name)
        if cid is None:
            return 0
        _, _, pay = self.engine.validate_action(self.me, "BUILD_CARD", cid)
        return pay.get("bank_cost", 0)

    def _stage_index(self):
        return self.engine.players[self.me].wonder_stages_built

    def apply_turn(self, announces):
        """Apply every seat's ACTION_ANNOUNCE for this turn to Member 3's engine."""
        actions = []
        for seat, a in sorted(announces.items()):
            if not a or seat in self.net.gone:
                continue
            pid = self.peer_names[seat]
            kind = a.get("action")
            if kind == "BUILD":
                cid = card_id(self.age, a.get("card_id"))
                actions.append({"peer_id": pid, "action": "BUILD_CARD", "card_id": cid or PLACEHOLDER_CARD})
            elif kind == "WONDER_STAGE":
                actions.append({"peer_id": pid, "action": "BUILD_WONDER", "card_id": PLACEHOLDER_CARD})
            else:
                own = card_id(self.age, self.my_pick[0]) if seat == self.my_seat else None
                actions.append({"peer_id": pid, "action": "DISCARD", "card_id": own or PLACEHOLDER_CARD})
        legal = []
        for act in actions:
            ok, msg, _ = self.engine.validate_action(act["peer_id"], act["action"], act["card_id"])
            if ok:
                legal.append(act)
            else:
                print(f"\n[!] ignoring illegal move by {act['peer_id']}: {msg}")
        self.engine.apply_turn_actions(legal)
        for act in legal:
            if act["peer_id"] != self.me:
                what = ("built " + cards_db.card_name(act["card_id"]) if act["action"] == "BUILD_CARD"
                        else "built a wonder stage" if act["action"] == "BUILD_WONDER" else "discarded")
                print(f"  {act['peer_id']} {what}")
        self.turn += 1

    def _age_end(self, age):
        payload = self.engine.age_end_payload(self.me, age)
        self.layer.broadcast_reliable(MSG_TYPES["AGE_END"], payload)
        result = self.engine.resolve_age_end()
        print(f"\n=== End of Age {age}: military ===")
        for pid, r in result["military_results"].items():
            print(f"  {pid}: {r['shields']} shields, tokens {r['tokens_gained']}, military total {r['total_military_score']}")
        time.sleep(1.0)
        for peer, report in self.age_end_reports[age].items():
            seat = self.net.peer_to_seat.get(peer)
            if seat is None or seat in self.net.gone:
                continue
            expected = self.engine.players[self.peer_names[seat]].get_total_shields()
            if report.get("shields") != expected:
                self.reporter.send_error("AGE_MISMATCH", seat,
                                         f"Age {age}: reported {report.get('shields')} shields, expected {expected}")
        self.age = age + 1
        self.turn = 1

    def _peer_left(self, peer_id):
        print(f"\n[!] peer {peer_id} left the game")
        self.net.peer_left(peer_id)

    # -------- end of game (Member 3's EndGameConsensusManager)
    def finish(self):
        report = self.scores.generate_local_score_report()
        self.layer.broadcast_reliable(MSG_TYPES["SCORE_REPORT"], report)
        live = [s for s in range(self.k) if s not in self.net.gone]
        end = time.time() + 5
        while time.time() < end and not all(self.seat_to_peer[s] in self.score_reports
                                            for s in live if s != self.my_seat):
            time.sleep(0.1)
        for peer, rep in list(self.score_reports.items()):
            self.scores.register_peer_score_report(self.peer_names[self.net.peer_to_seat[peer]], rep)
        for pid in self.scores.mismatches():
            seat = self.peer_names_inv(pid)
            self.reporter.send_error("SCORE_MISMATCH", seat, "SCORE_REPORT disagrees with my computation")

        # GAME_END for the live players (left players are listed by Member 3 only if they reported)
        rows = []
        for s in live:
            pid = self.peer_names[s]
            total = self.scores.compute_score(pid)["total"]
            rows.append({"seat": s, "total": total, "coins": self.engine.players[pid].coins})
        rows.sort(key=lambda r: (r["total"], r["coins"]), reverse=True)
        game_end = {"winner_seat": rows[0]["seat"], "final_scores": rows}
        self.layer.broadcast_reliable(MSG_TYPES["GAME_END"], game_end)

        print("\n=== Final scores ===")
        cols = ["military", "treasury", "wonder", "civilian", "scientific", "commercial", "guilds", "total"]
        print("seat  " + "  ".join(f"{c[:5]:>5}" for c in cols) + "  coins")
        for row in rows:
            s = row["seat"]
            sc = self.scores.compute_score(self.peer_names[s])
            sc["scientific"] = sc["science"]
            me = "  <- you" if s == self.my_seat else ""
            print(f"{s:>4}  " + "  ".join(f"{sc[c]:>5}" for c in cols) + f"  {row['coins']:>5}{me}")
        print(f"\nWinner: seat {rows[0]['seat']} (peer {self.seat_to_peer[rows[0]['seat']]})")

    def peer_names_inv(self, pid):
        return next(s for s, name in self.peer_names.items() if name == pid)

    # -------- terminal
    def _show_status(self):
        p = self.engine.players[self.me]
        built = ", ".join(cards_db.card_name(c) for c in p.built_cards) or "nothing yet"
        print(f"\n--- Age {self.age}, turn {self.turn} | seat {self.my_seat} | {p.coins} coins | "
              f"wonder stages {p.wonder_stages_built}/{len(p.wonder_data['stages'])} ---")
        print(f"Built: {built}")

    def _show_table(self):
        for s in range(self.k):
            p = self.engine.players[self.peer_names[s]]
            built = ", ".join(cards_db.card_name(c) for c in p.built_cards) or "-"
            gone = " (left)" if s in self.net.gone else ""
            print(f"  seat {s}{gone}: {p.coins} coins, {p.get_total_shields()} shields, "
                  f"stages {p.wonder_stages_built} | {built}")

    def terminal_input(self, prompt=""):
        """Replaces input() inside draft_engine so chat commands work while choosing a card."""
        while True:
            line = _real_input(prompt)
            text = line.strip()
            if text.startswith("/all "):
                self.chat.send_gm(text[5:])
            elif text.startswith("/dm "):
                parts = text.split(" ", 2)
                try:
                    peer = self.seat_to_peer[int(parts[1])]
                    if not self.chat.send_dm(peer, parts[2] if len(parts) > 2 else ""):
                        print("  message too long")
                except (ValueError, KeyError, IndexError):
                    print("  usage: /dm <seat> <text>")
            elif text == "/status":
                self._show_table()
            elif text == "/quit":
                self.consensus.quit()
                print("You left the game.")
                os._exit(0)
            else:
                return line

    def play(self):
        draft_engine.input = self.terminal_input           # chat commands while choosing
        draft_engine.run_game(self.net, self.my_seat, self.k, self.hands, self.engine, self._pick,
                              get_trade_plan_fn=self._trade_plan, on_age_end_fn=self._age_end,
                              get_stage_index_fn=self._stage_index, get_coin_cost_fn=self._coin_cost)
        self.finish()


_real_input = builtins.input


def main(argv=None):
    ap = argparse.ArgumentParser(description="7 Wonders over 7WD (CSNETWK MP)")
    ap.add_argument("--room", required=True, help="room code; everyone in the game uses the same one")
    ap.add_argument("--name", required=True, help="your display name")
    ap.add_argument("--host", help="your IP address (default: detected automatically)")
    ap.add_argument("--verbose", action="store_true", help="print every packet sent and received")
    args = ap.parse_args(argv)

    game = Game(args)
    try:
        if not game.run_setup():
            sys.exit(1)
        game.build_table()
        game.play()
    except (KeyboardInterrupt, EOFError):
        print("\nLeaving the game.")
        game.consensus.quit()
    finally:
        game.setup.stop()
        time.sleep(0.5)
        os._exit(0)


if __name__ == "__main__":
    main()
