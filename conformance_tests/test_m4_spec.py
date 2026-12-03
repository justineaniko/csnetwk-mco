"""Member 4 (draft_engine.py) vs RFC 7WD-1 §7.7-7.9, §8.3, §10, §11."""
import hashlib, sys, os
from common import check, summary, REPO
sys.path.insert(0, os.path.join(REPO, "member4_draft_engine"))
import draft_engine as D

# ---------- §8.3 CARD_COMMIT / CARD_REVEAL ----------
nonce, commit = D.make_card_commit(1, 2, "Clay Pit", "BUILD")
check("§8.3", "CARD_COMMIT payload is {age, turn, commitment}", set(commit) == {"age", "turn", "commitment"})
check("§7.8", "commitment = SHA256(card_id || action || nonce), 64 hex",
      commit["commitment"] == hashlib.sha256(("Clay Pit" + "BUILD" + nonce).encode()).hexdigest() and len(commit["commitment"]) == 64)
check("§8.3", "nonce is 64 hex chars", len(nonce) == 64 and int(nonce, 16) >= 0)
rb = D.make_card_reveal(1, 2, "Clay Pit", "BUILD", nonce)
rd = D.make_card_reveal(1, 2, "Clay Pit", "DISCARD", nonce)
check("§8.3", "CARD_REVEAL for BUILD has {age, turn, action, nonce, card_id}", set(rb) == {"age", "turn", "action", "nonce", "card_id"})
check("§7.8", "CARD_REVEAL for DISCARD / WONDER_STAGE omits card_id", "card_id" not in rd)
check("§7.8", "a matching BUILD reveal verifies", D.verify_card_reveal(commit["commitment"], rb))
check("§7.8", "a BUILD reveal with a different card is rejected", not D.verify_card_reveal(commit["commitment"], dict(rb, card_id="Lumber Yard")))
check("§7.8", "a reveal for the wrong age/turn is rejected",
      not D.verify_card_reveal(commit["commitment"], dict(rb, turn=3), 1, 2) and D.verify_card_reveal(commit["commitment"], rb, 1, 2),
      "verify_card_reveal ignores age and turn")

# ---------- §8.3 ACTION_ANNOUNCE ----------
a = D.build_action_announce(1, 2, "BUILD", card_id="Clay Pit", coins_paid=2,
                            resources_bought=[{"from_seat": 0, "resource": "WOOD", "qty": 1}])
check("§8.3", "ACTION_ANNOUNCE BUILD shape {action, age, turn, card_id, cost_paid{coins, resources_bought}}",
      set(a) == {"action", "age", "turn", "card_id", "cost_paid"} and set(a["cost_paid"]) == {"coins", "resources_bought"})
check("§8.3", "DISCARD announce is {action, age, turn}", set(D.build_action_announce(1, 2, "DISCARD")) == {"action", "age", "turn"})

# ---------- §7.9 / §8.3 resource messages ----------
class FakeNet:
    """Records calls; neighbour always offers 2 units at 2 coins."""
    def __init__(self, offer=True): self.log, self.offer = [], offer
    def send(self, seat, typ, payload): self.log.append(("send", seat, typ, payload))
    def broadcast(self, typ, payload): self.log.append(("bcast", None, typ, payload))
    def wait_for(self, seat, typ, timeout=None):
        self.log.append(("wait", seat, typ, None))
        if typ == "RESOURCE_OFFER": return {"resource": "WOOD", "qty_available": 2, "price_per_unit": 2} if self.offer else None
        if typ == "HAND_PASS": return {"cards": []}
    def wait_for_all(self, typ, timeout=None):
        self.log.append(("waitall", None, typ, None)); return {}
n = FakeNet()
act, coins, bought = D.resolve_trade_or_fallback(n, 1, 2, "BUILD", [{"neighbor_seat": 0, "resource": "WOOD", "quantity": 1}])
q = [p for k, s, t, p in n.log if t == "RESOURCE_QUERY"][0]
b = [p for k, s, t, p in n.log if t == "RESOURCE_BUY"][0]
check("§8.3", "RESOURCE_QUERY payload is {resource, qty}", set(q) == {"resource", "qty"}, f"sent {sorted(q)}")
o = D.handle_resource_query({"age": 1, "turn": 2, "resource": "WOOD", "qty": 1}, 2, 2)
check("§8.3", "RESOURCE_OFFER payload is {resource, qty_available, price_per_unit}", set(o) == {"resource", "qty_available", "price_per_unit"}, f"sent {sorted(o)}")
check("§8.3", "RESOURCE_BUY payload is {resource, qty, coins}", set(b) == {"resource", "qty", "coins"}, f"sent {sorted(b)}")
check("§8.3", "resources_bought entries in ACTION_ANNOUNCE are {from_seat, resource, qty}",
      bought and set(bought[0]) == {"from_seat", "resource", "qty"}, f"built {sorted(bought[0]) if bought else None}")
import rules_engine as RE
eng = RE.GameRulesEngine(["L", "M", "R"], {"L": ("gizah", "A"), "M": ("babylon", "A"), "R": ("ephesos", "A")})
eng.players["L"].built_cards = ["lumber_yard"]
base = eng.resource_offer("L", "M", "WOOD")
eng.players["M"].built_cards = ["west_trading_post"]      # buyer's discount from its LEFT neighbour (L)
disc = eng.resource_offer("L", "M", "WOOD")
main_src = open(os.path.join(REPO, "main.py")).read()
check("§7.9", "the seller computes price_per_unit itself (1 with a buyer's discount, else 2) and answers queries",
      base == (1, 2) and disc == (1, 1) and "_on_resource_query" in main_src, f"no discount: {base}, with West TP: {disc}")
n2 = FakeNet(offer=False)
D.resolve_trade_or_fallback(n2, 1, 2, "BUILD", [{"neighbor_seat": 0, "resource": "WOOD", "quantity": 1}])
errs = [p for k, s, t, p in n2.log if t == "ERROR"]
err = errs[0] if errs else {}
queries = sum(1 for k, s, t, p in n2.log if t == "RESOURCE_QUERY")
check("§7.9", "no offer after T_RESOURCE_TIMEOUT -> RESOURCE_QUERY is re-sent once", queries == 2)
check("§8.3", "ERROR payload has {code, offending_peer, detail, incident_id}",
      {"code", "offending_peer", "detail", "incident_id"} <= set(err), f"sent {sorted(err)}")

# ---------- §7.8 step order: COMMIT before any trading ----------
n3 = FakeNet()
D.run_draft_turn(n3, 1, 3, 1, 1, ["A", "B"], rules=None, pick_fn=lambda h: ("A", "BUILD"),
                 get_trade_plan_fn=lambda c, a: [{"neighbor_seat": 0, "resource": "WOOD", "quantity": 1}])
order = [t for k, s, t, p in n3.log if k in ("send", "bcast")]
check("§7.8", "order is COMMIT -> REVEAL -> trade (QUERY/BUY) -> ANNOUNCE -> HAND_PASS",
      order.index("CARD_COMMIT") < order.index("RESOURCE_QUERY"), f"actual order: {order}")

# ---------- §7.8 step 6 / §3 pass direction ----------
# Seat i's left neighbour is seat (i-1 mod k)  (§7.6). Ages I and III pass left, Age II right.
check("§7.8/§7.6", "Age I hand goes to the LEFT neighbour = seat (i-1 mod k)",
      D.get_pass_neighbors(1, 3, 1)[0] == 0, f"seat 1 sends to seat {D.get_pass_neighbors(1, 3, 1)[0]}")
check("§7.8/§7.6", "Age II hand goes to the RIGHT neighbour = seat (i+1 mod k)",
      D.get_pass_neighbors(1, 3, 2)[0] == 2, f"seat 1 sends to seat {D.get_pass_neighbors(1, 3, 2)[0]}")
n4 = FakeNet()
D.run_draft_turn(n4, 1, 3, 1, 6, ["A", "B"], None, lambda h: ("A", "DISCARD"))
hp = [p for k, s, t, p in n4.log if t == "HAND_PASS"][0]
check("§7.8", "Turn 6 HAND_PASS carries an empty cards array", hp["cards"] == [])
n5 = FakeNet()
D.run_draft_turn(n5, 1, 3, 1, 2, ["A", "B", "C"], None, lambda h: ("A", "WONDER_STAGE"), get_stage_index_fn=lambda: 1)
ws = [p for k, s, t, p in n5.log if t == "ACTION_ANNOUNCE"][0]
check("§8.3", "WONDER_STAGE announce carries an integer stage_index", isinstance(ws.get("stage_index"), int), f"stage_index={ws.get('stage_index')}")

# ---------- §10 timers, §11 codes ----------
check("§10", "T_TURN_TIMEOUT is 8 s", D.T_TURN_TIMEOUT == 8.0, f"is {D.T_TURN_TIMEOUT}")
import inspect
src = inspect.getsource(D)
check("§8.2", "only spec error codes are sent", "ILLEGAL_MOVE" not in src, "sends ERROR code 'ILLEGAL_MOVE' (not in the 7 allowed codes)")

# ---------- §11.3 a peer that misses the barrier ----------
class PartialNet(FakeNet):
    def wait_for_all(self, typ, timeout=None):
        # peer 2 committed, but peer 0 never did (timed out); both reveal
        if typ == "CARD_COMMIT": return {2: {"commitment": "0" * 64}}
        if typ == "CARD_REVEAL": return {2: {"action": "DISCARD", "nonce": "0" * 64}, 0: {"action": "DISCARD", "nonce": "0" * 64}}
        return {}
try:
    D.run_draft_turn(PartialNet(), 1, 3, 1, 2, ["A", "B"], None, lambda h: ("A", "DISCARD"))
    check("§11.3", "a peer that missed the COMMIT barrier doesn't crash the turn", True)
except Exception as e:
    check("§11.3", "a peer that missed the COMMIT barrier doesn't crash the turn", False, f"{type(e).__name__}: {e}")

# ---------- integration with Member 3 ----------
import rules_engine
check("integration", "rules.is_valid_free_build (called for zero-cost BUILDs) exists in Member 3's engine",
      hasattr(rules_engine.GameRulesEngine, "is_valid_free_build"), "GameRulesEngine has no is_valid_free_build")
check("integration", "turn results are applied to Member 3's engine (coins, built cards)",
      "apply_turn_actions" in main_src, "nothing calls apply_turn_actions")
check("§7.10/§7.11", "AGE_END, SCORE_REPORT and GAME_END are sent",
      all(f'MSG_TYPES["{x}"]' in main_src for x in ("AGE_END", "SCORE_REPORT", "GAME_END")))
summary()
