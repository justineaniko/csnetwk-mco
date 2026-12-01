import hashlib
import secrets

T_TURN_TIMEOUT = 30.0
VALID_ACTION = {"BUILD", "WONDER_STAGE", "DISCARD"}

# === [1] Terminal UI ===

# Print cards in hand, ask player for card num + action, check if valid & affordable
# Returns (card_id, action)
def get_choice(hand: list[str], can_afford) -> tuple[str, str]:
    while True:
        print("\nCards:")
        for idx, item in enumerate(hand):
            print(f"[{idx}] {item}")
        print("Action: BUILD | WONDER_STAGE | DISCARD")

        pchoice = input("Input your choice [CardNum ACTION]: ").strip().split()
        if len(pchoice) != 2:
            print("Enter your choice in format -> CardNum ACTION: ")
            continue

        pnum, paction = pchoice[0], pchoice[1].upper()

            
        # Make sure card num is an actual int inside hand range
        try:
            idx = int(pnum) 
            pcard = hand[idx] if 0 <= idx < len(hand) else None
        except ValueError:
            pcard = None

        if pcard is None or paction not in VALID_ACTION:
            print("Invalid number or action. Try again.")
            continue

        if paction == "BUILD" and can_afford(pcard) is False:
            print(f"Cannot afford {pcard}. Pick another card or action.")
            continue

        return pcard, paction

# === [2] Card Commit & Reveal ===

# Finalize card + action, add random nonce, hash with SHA-256, put in dict
# Returns (nonce, commit_payload)
def make_card_commit(age: int, turn: int, card_id: str, action: str) -> tuple[str, dict]:
    nonce = secrets.token_hex(32)
    raw = (card_id + action + nonce).encode("utf-8")
    commitment = hashlib.sha256(raw).hexdigest()
    payload = {
        "age": age,
        "turn": turn,
        "commitment": commitment
    }
    return nonce, payload

# Reveal move after commit barrier; only include card_id on BUILD 
# Returns reveal_payload dict
def make_card_reveal(age: int, turn: int, card_id: str, action: str, nonce: str) -> dict:
    payload = {
        "age": age,
        "turn": turn,
        "action": action,
        "nonce": nonce
    }

    if action == "BUILD":
        payload["card_id"] = card_id

    return payload

# Check other player's reveal against their saved commit hash/valid 64-char nonce for hidden moves)
# Returns True if legit, False if tampered/invalid
def verify_card_reveal(saved_commitment: str, reveal_payload: dict) -> bool:
    action = reveal_payload.get("action")
    nonce = reveal_payload.get("nonce", "")

    if action == "BUILD":
        card_id = reveal_payload.get("card_id")
        if not card_id:
            return False
        raw = (card_id + action + nonce).encode("utf-8")
        commitment_hash = hashlib.sha256(raw).hexdigest()

        if commitment_hash == saved_commitment:
            return True
        
    if (action == "WONDER_STAGE" or action == "DISCARD") and len(nonce) == 64:
        return True
    else:
        return False

# === [3] Action Announce & Build Check ===

# Add full move details (BUILD w/ cost, WONDER_STAGE w/ stage_index, or DISCARD)
# Returns announce dict to broadcast
def build_action_announce(
    age: int, turn: int, action: str,
    card_id: str | None = None,
    coins_paid: int = 0, 
    resources_bought: list[dict] | None = None,
    stage_index: int | None = None,
) -> dict:
    
    if action == "BUILD":
        return {
            "action": "BUILD",
            "age": age,
            "turn": turn,
            "card_id": card_id,
            "cost_paid": {
                "coins": coins_paid,
                "resources_bought": resources_bought or []
            }
        }

    elif action == "WONDER_STAGE":
        return {
            "action": "WONDER_STAGE",
            "age": age,
            "turn": turn,
            "stage_index": stage_index
        }

    else:
        return {
            "action": "DISCARD",
            "age": age,
            "turn": turn
        }

# Check incoming announce; if BUILD paid 0 coins & 0 trades, ask rules if free chain build is valid
# Returns True if valid, False if illegal free build
def verify_action_announce(sender_seat: int, announce: dict, rules) -> bool:
    if announce.get("action") != "BUILD":
        return True

    cost_paid = announce.get("cost_paid", {})
    coins_paid = cost_paid.get("coins", 0)
    resources_bought = cost_paid.get("resources_bought", [])

    if coins_paid == 0 and len(resources_bought) == 0:
        card_id = announce.get("card_id")
        return rules.is_valid_free_build(sender_seat, card_id)
    return True

# === [4] Resource (Query, Offer, Buy) ===

# Reply to a neighbor asking if have a resource, stating our qty & unit price
# Returns RESOURCE_OFFER dict
def handle_resource_query(query_payload: dict, quantity_available: int, price_per_unit: int) -> dict:
    return {
        "age": query_payload["age"],
        "turn": query_payload["turn"],
        "resource": query_payload["resource"],
        "quantity_available": quantity_available,
        "price_per_unit": price_per_unit
    }

# Build final purchase receipt w/ total_coins calculated
# Returns RESOURCE_BUY dict
def make_resource_buy(age: int, turn: int, resource: str, quantity: int, price_per_unit: int) -> dict:
    return {
        "age": age,
        "turn": turn,
        "resource": resource,
        "quantity": quantity,
        "price_per_unit": price_per_unit,
        "total_coins": quantity * price_per_unit
    }

# Send RESOURCE_QUERY to neighbor w/ 5s timeout + 1 retry; broadcast ERROR(TIMEOUT) if both fail
# Returns RESOURCE_OFFER dict if they reply, or None on timeout
def query_neighbor_with_retry(
    net, neighbor_seat: int,
    age: int, turn: int,
    resource: str, timeout: float = 5.0,
) -> dict | None:
    
    ask_payload = {
        "age": age,
        "turn": turn,
        "resource": resource
    }

    # Try initial query + 1 retry (2 tries total)
    for _ in range(2):
            net.send(neighbor_seat, "RESOURCE_QUERY", ask_payload)
            reply = net.wait_for(neighbor_seat, "RESOURCE_OFFER", timeout=timeout)
            if reply is not None:
                return reply

    # Both tries timed out -> broadcast ERROR w/ 16-char incident_id
    incident_id = secrets.token_hex(8)
    error_payload = {
        "code": "TIMEOUT",
        "incident_id": incident_id,
        "offender_seat": neighbor_seat,
        "age": age,
        "turn": turn
    }

    net.broadcast("ERROR", error_payload)
    return None

# Run all neighbor trades needed for chosen card; if any trade fails/times out, fall back to DISCARD
# Returns (final_action, total_coins_paid, resources_bought)
def resolve_trade_or_fallback(
    net,
    age: int,
    turn: int,
    action: str,
    trade_plan: list[dict] | None,
) -> tuple[str, int, list[dict]]:
    if not trade_plan or action == "DISCARD":
        return action, 0, []

    total_coins = 0
    resources_bought = []

    for item in trade_plan:
        seat = item["neighbor_seat"]
        res = item["resource"]
        qty = item["quantity"]

        offer = query_neighbor_with_retry(net, seat, age, turn, res)
        if offer is None or offer.get("quantity_available", 0) < qty:
            print(f"Trade with seat {seat} for {res} failed: doing DISCARD.")
            return "DISCARD", 0, []

        price = offer["price_per_unit"]
        buy_payload = make_resource_buy(age, turn, res, qty, price)
        net.send(seat, "RESOURCE_BUY", buy_payload)

        total_coins += buy_payload["total_coins"]
        resources_bought.append({
            "seat": seat,
            "resource": res,
            "quantity": qty,
            "coins": buy_payload["total_coins"],
        })

    return action, total_coins, resources_bought

# === [5] Main Loop ===

# Get who to pass cards to & receive from (Ages 1 & 3 = left/right, Age 2 = right/left)
# Returns (send_to, receive_from)
def get_pass_neighbors(my_seat: int, num_players: int, age: int) -> tuple[int, int]:
    left_seat = (my_seat + 1) % num_players
    right_seat = (my_seat - 1) % num_players

    if age == 2:
        return (right_seat, left_seat)
    return (left_seat, right_seat)

# Run 1 full turn: pick -> trade -> commit barrier -> reveal & verify -> announce & verify -> pass hand
# Returns next turn's incoming hand (list of card_ids)
def run_draft_turn(
    net, my_seat: int, num_players: int, 
    age: int, turn: int, hand: list[str],
    rules, pick_fn,
    get_trade_plan_fn=None) -> list[str]:

    # Step 1 Pick card & move
    card_id, action = pick_fn(hand)

    # Do neighbor trades if needed (falls back to DISCARD if trade fails)
    trade_plan = get_trade_plan_fn(card_id, action) if get_trade_plan_fn else None
    action, coins_paid, resources_bought = resolve_trade_or_fallback(
        net, age, turn, action, trade_plan
    )

    # Step 2 Commit & wait for peers
    nonce, commit_msg = make_card_commit(age, turn, card_id, action)
    net.broadcast("CARD_COMMIT", commit_msg)
    all_commits = net.wait_for_all("CARD_COMMIT", timeout=T_TURN_TIMEOUT)

    # Step 3 Reveal + verify
    reveal_msg = make_card_reveal(age, turn, card_id, action, nonce)
    net.broadcast("CARD_REVEAL", reveal_msg)
    all_reveals = net.wait_for_all("CARD_REVEAL", timeout=T_TURN_TIMEOUT)

    for peer_seat, peer_reveal in all_reveals.items():
        saved_hash = all_commits[peer_seat]["commitment"]
        if not verify_card_reveal(saved_hash, peer_reveal):
            net.broadcast("ERROR", {"code": "COMMITMENT_MISMATCH", "offender_seat": peer_seat})


    # Step 4 Announce + verify
    announce_msg = build_action_announce(age, turn, action, card_id=card_id, coins_paid=coins_paid, resources_bought=resources_bought) 
    net.broadcast("ACTION_ANNOUNCE", announce_msg)
    all_announces = net.wait_for_all("ACTION_ANNOUNCE", timeout=T_TURN_TIMEOUT)

    for peer_seat, peer_announce in all_announces.items():
            if not verify_action_announce(peer_seat, peer_announce, rules):
                net.broadcast("ERROR", {"code": "ILLEGAL_MOVE", "offender_seat": peer_seat})

    # Step 5 Remove card & pass card
    remaining = list(hand)
    remaining.remove(card_id)

    if turn == 6:
        cards_to_pass = []
    else:
        cards_to_pass = remaining

    hand_to_pass = {
        "age": age,
        "turn": turn, 
        "cards": cards_to_pass
    }

    send_to, receive_from = get_pass_neighbors(my_seat, num_players, age)
    net.send(send_to, "HAND_PASS", hand_to_pass)
    incoming = net.wait_for(receive_from, "HAND_PASS", timeout=T_TURN_TIMEOUT)
    return incoming["cards"]

# Loop turns 1..6 for a single Age, updating hand each turn
# Returns final empty hand [] after Turn 6
def run_age(
    net, my_seat: int, num_players: int,
    age: int, starting_hand: list[str], rules,
    pick_fn,
    get_trade_plan_fn=None) -> list[str]:

    hand = starting_hand

    for turn in range(1, 7):
        hand = run_draft_turn(
            net, my_seat, num_players, age, turn, hand, rules, pick_fn, get_trade_plan_fn
        )
    return hand

# Run all 3 Ages x 6 turns from start to finish
# Returns None
def run_game(
    net, my_seat: int, num_players: int,
    age_hands: dict[int, list[str]],
    rules, pick_fn, get_trade_plan_fn=None,
    on_age_end_fn=None) -> None:

    for age in range(1, 4):

        run_age(
            net,
            my_seat,
            num_players,
            age,
            age_hands[age],
            rules,
            pick_fn,
            get_trade_plan_fn,
        )

        if on_age_end_fn:
            on_age_end_fn(age)