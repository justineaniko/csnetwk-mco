"""Member 3 vs RFC 7WD-1 §7.8-7.11, §8.2-8.3."""
import io, contextlib
from common import check, summary
import cards_db as C
from rules_engine import GameRulesEngine, _find_cheapest_trade
from player_state import PlayerState
from scoring import compute_science_points, calculate_player_score, EndGameConsensusManager

# ---- §8.2 identifiers on the wire ----
names_ok = all(C.card_name(C.card_id_from_name(n, a)) == n for a in (1, 2, 3) for n in C.build_age_deck(a, 7))
check("§8.2", "cards go on the wire by exact name (deck = names; name <-> engine id round-trips, Age-aware)",
      names_ok and "Clay Pit" in C.build_age_deck(1, 3) and C.card_id_from_name("Loom", 1) != C.card_id_from_name("Loom", 2))
res = set()
for c in C.CARDS.values():
    res |= set(c["cost"].get("resources", {}))
    if c["effect"]["type"] == "RESOURCE":
        for o in c["effect"]["options"]: res |= set(o)
check("§8.2", "resource names are exactly WOOD ORE CLAY STONE GLASS PAPYRUS TEXTILE",
      res == {"WOOD","ORE","CLAY","STONE","GLASS","PAPYRUS","TEXTILE"}, f"uses {sorted(res)}")
dupes = sorted({c["name"] for c in C.CARDS.values() if sum(1 for d in C.CARDS.values() if d["name"] == c["name"]) > 1})

# ---- §7.6 deck composition for k players ----
for k in (3, 4, 5, 6, 7):
    ok = all(len(C.build_age_deck(a, k)) == 7 * k - ((k + 2) if a == 3 else 0) for a in (1, 2, 3))
    check("§7.6", f"card database can build all three Age decks for {k} players (7 cards x {k} hands)", ok)

# ---- §7.9 trade prices ----
def table(ws=("gizah","babylon","ephesos")):
    return GameRulesEngine(["L","M","R"], {"L": (ws[0],"A"), "M": (ws[1],"A"), "R": (ws[2],"A")})
e = table(); me, L, R = e.players["M"], e.players["L"], e.players["R"]
L.built_cards = ["lumber_yard"]; R.built_cards = ["lumber_yard"]; me.coins = 10
ok, cost, pl, pr = _find_cheapest_trade({"WOOD": 1}, me, L, R)
check("§7.9", "base price is 2 coins per unit", ok and cost == 2, (cost, pl, pr))
me.built_cards = ["west_trading_post"]
ok, cost, pl, pr = _find_cheapest_trade({"WOOD": 1}, me, L, R)
check("§7.9", "West Trading Post: raw materials from the LEFT neighbour for 1", ok and cost == 1 and pl == 1, (cost, pl, pr))
L.built_cards = []
ok, cost, pl, pr = _find_cheapest_trade({"WOOD": 1}, me, L, R)
check("§7.9", "West Trading Post does not discount the right neighbour", ok and cost == 2 and pr == 2, (cost, pl, pr))
me.built_cards = ["east_trading_post"]; L.built_cards = ["lumber_yard"]; R.built_cards = []
ok, cost, pl, pr = _find_cheapest_trade({"WOOD": 1}, me, L, R)
check("§7.9", "East Trading Post does not discount the left neighbour", ok and cost == 2, (cost, pl, pr))
me.built_cards = ["marketplace"]; L.built_cards = [gid for gid, c in C.CARDS.items() if c["name"] == "Glassworks"][:1]
ok, cost, pl, pr = _find_cheapest_trade({"GLASS": 1}, me, L, R)
check("§7.9", "Marketplace: manufactured goods for 1 from either neighbour", ok and cost == 1, (cost, pl, pr))
me.built_cards = ["west_trading_post", "marketplace"]; L.built_cards = ["lumber_yard"]
ok, cost, *_ = _find_cheapest_trade({"WOOD": 1}, me, L, R)
check("§7.9", "two discounts on the same purchase still give 1, not less", cost == 1, cost)
e2 = table(("gizah","olympia","ephesos")); o = e2.players["M"]; o.wonder_side = "B"; o.wonder_data = C.get_wonder("olympia","B")
o.wonder_stages_built = 1; e2.players["R"].built_cards = ["ore_vein"]; o.coins = 10
ok, cost, *_ = _find_cheapest_trade({"ORE": 1}, o, e2.players["L"], e2.players["R"])
check("§7.9", "Olympia side B first stage: raw materials for 1 from either neighbour", ok and cost == 1, cost)
e3 = table(); m3 = e3.players["M"]; m3.coins = 10; e3.players["L"].built_cards = ["west_trading_post", "lumber_yard"]
ok, cost, *_ = _find_cheapest_trade({"WOOD": 1}, m3, e3.players["L"], e3.players["R"])
check("§7.9", "the SELLER's trading post does not lower the buyer's price", cost == 2, cost)

# ---- §7.8 / §7.11 build rules ----
e = table(); p = e.players["M"]; p.coins = 3
prev = next(cid for cid, c in C.CARDS.items() if c.get("chains_to"))
nxt = C.CARDS[prev]["chains_to"][0]; p.built_cards = [prev]
ok, msg, pay = e.validate_action("M", "BUILD_CARD", nxt)
check("§7.11", f"chaining: {C.CARDS[nxt]['name']} is free after {C.CARDS[prev]['name']}", ok and pay.get("free_via_chain") and pay["bank_cost"] == 0, msg)
ok, msg, _ = e.validate_action("M", "BUILD_CARD", prev)
check("rules", "cannot build a second copy of a card already built", not ok, msg)
before = p.coins
with contextlib.redirect_stdout(io.StringIO()):
    e.apply_turn_actions([{"peer_id": "M", "action": "DISCARD", "card_id": "lumber_yard"},
                          {"peer_id": "L", "action": "DISCARD", "card_id": "stone_pit"},
                          {"peer_id": "R", "action": "DISCARD", "card_id": "ore_vein"}])
check("§8.3", "DISCARD gives exactly +3 coins", p.coins == before + 3)

# ---- §7.10 military ----
e = table(); e.players["M"].built_cards = ["stockade"] if "stockade" in C.CARDS else [cid for cid,c in C.CARDS.items() if c["effect"]["type"]=="MILITARY"][:1]
out = e.resolve_age_end()
check("§7.10", "Age I win = +1, loss = -1, tie = nothing",
      e.players["M"].military_tokens == [1, 1] and e.players["L"].military_tokens == [-1], (e.players["M"].military_tokens, e.players["L"].military_tokens))
ae = e.age_end_payload("M", 1)
check("§8.3", "AGE_END payload is {age, shields} for this peer", set(ae) == {"age", "shields"}, f"keys: {sorted(ae)}")

# ---- §7.11 scoring ----
check("§7.11", "science: t²+c²+g²+7·min — (1,1,1) = 10", compute_science_points(1, 1, 1, 0) == 10)
check("§7.11", "science with a wildcard picks the best assignment — (2,1,1)+1 wild = 3²+1+1... = best 18? ",
      compute_science_points(1, 1, 1, 1) == max((a*a+b*b+c*c+7*min(a,b,c)) for a,b,c in [(2,1,1),(1,2,1),(1,1,2)]))
e = table(); p = e.players["M"]; p.coins = 8
sc = calculate_player_score(p, *e.get_neighbors("M"))
check("§7.11", "treasury = floor(coins / 3)", sc["treasury"] == 2)
check("§7.11", "total equals the sum of the seven categories",
      sc["total"] == sum(sc[k] for k in ("military","treasury","wonder","civilian","commercial","guilds","science")))
spec_keys = {"military","treasury","wonder","civilian","scientific","commercial","guilds","total"}
cm = EndGameConsensusManager(e, "M")
rep = cm.generate_local_score_report()
check("§8.3", "SCORE_REPORT payload is flat {military, treasury, wonder, civilian, scientific, commercial, guilds, total}",
      set(rep) == spec_keys, f"actual keys: {sorted(rep)}")
for pid in ("L", "R"): cm.register_peer_score_report(pid, EndGameConsensusManager(e, pid).generate_local_score_report())
ok, msg, end = cm.check_consensus()
check("§8.3", "GAME_END payload is {winner_seat, final_scores:[{seat, total, coins}]}",
      set(end) == {"winner_seat", "final_scores"} and all(set(r) == {"seat", "total", "coins"} for r in end["final_scores"]),
      f"actual keys: {sorted(end)}")
cm.register_peer_score_report("L", dict(cm.received_reports["L"], total=999))
check("§7.11", "a SCORE_REPORT that disagrees with our own computation is caught", cm.check_consensus()[0] is False)
summary()
