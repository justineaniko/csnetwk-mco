import hashlib
import os

from .constants import GUILD_CARDS, WONDER_BOARDS


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

class SeededPRNG:
    """PRNG based on SHA256(seed || counter) for deterministic shuffling and random numbers."""

    def __init__(self, seed: bytes) -> None:
        self.seed = seed
        self.counter = 0

    def next_bytes(self, length: int) -> bytes:
        """Return `length` bytes of pseudo-random data"""
        out = bytearray()
        while len(out) < length:
            block = hashlib.sha256(self.seed + self.counter.to_bytes(8, "big")).digest()
            out.extend(block)
            self.counter += 1
        return bytes(out[:length])

    def randbelow(self, n: int) -> int:
        """Return a pseudo-random integer in the range [0, n)"""
        if n <= 0:
            raise ValueError("n must be positive")
        limit = (1 << 64) - ((1 << 64) % n)
        while True:
            val = int.from_bytes(self.next_bytes(8), "big")
            if val < limit:
                return val % n

    def shuffle(self, items: list) -> list:
        """Return a new list with the items shuffled deterministically based on the seed"""
        arr = list(items)
        for i in range(len(arr) - 1, 0, -1):
            j = self.randbelow(i + 1)
            arr[i], arr[j] = arr[j], arr[i]
        return arr


class RandomnessCeremony:
    """Manage the commit-reveal ceremony for generating a shared random seed among peers."""
    def __init__(
        self,
        my_peer_id: int,
        live_peer_ids: list[int],
        use_both_sides: bool = False,
        started_at: float = 0.0,
    ) -> None:
        self.my_peer_id = my_peer_id
        self.live_peer_ids = sorted(live_peer_ids)
        self.use_both_sides = use_both_sides
        self.started_at = started_at
        self.my_nonce_hex = os.urandom(32).hex()
        self.my_commitment_hex = sha256_hex(bytes.fromhex(self.my_nonce_hex))
        self.commits: dict[int, str] = {self.my_peer_id: self.my_commitment_hex}
        # A peer's own nonce counts as revealed: it is never sent back to itself.
        self.reveals: dict[int, str] = {self.my_peer_id: self.my_nonce_hex}
        self.reveal_started_at: float | None = None  # when the reveal barrier began (all commits in)
        self.shared_seed: bytes | None = None
        self.derived_state: dict | None = None

    def record_commit(self, peer_id: int, commitment_hex: str) -> None:
        if peer_id in self.live_peer_ids:
            self.commits[peer_id] = commitment_hex

    def all_commits_received(self) -> bool:
        return set(self.live_peer_ids).issubset(self.commits.keys())

    def all_reveals_received(self) -> bool:
        return set(self.live_peer_ids).issubset(self.reveals.keys())

    def record_and_verify_reveal(self, peer_id: int, nonce_hex: str) -> tuple[bool, str | None]:
        """Record a reveal from a peer and verify it against the previously received commitment"""
        expected = self.commits.get(peer_id)
        if not expected:
            return False, f"Missing commitment for peer {peer_id}"
        try:
            raw_nonce = bytes.fromhex(nonce_hex)
        except ValueError:
            return False, f"Invalid hex nonce from peer {peer_id}"
        actual = sha256_hex(raw_nonce)
        if actual != expected:
            return False, f"Commitment mismatch for peer {peer_id}"
        self.reveals[peer_id] = nonce_hex
        return True, None

    def drop_peers(self, peer_ids: list[int]) -> None:
        drop_set = set(peer_ids)
        self.live_peer_ids = [pid for pid in self.live_peer_ids if pid not in drop_set]
        for pid in drop_set:
            self.commits.pop(pid, None)
            self.reveals.pop(pid, None)

    def finalize_seed(self) -> bytes:
        parts = [
            bytes.fromhex(self.reveals[pid])
            for pid in sorted(self.live_peer_ids)
            if pid in self.reveals
        ]
        self.shared_seed = hashlib.sha256(b"".join(parts)).digest()
        return self.shared_seed

    def derive_session_setup(self, decks_by_age: dict[int, list[str]]) -> dict:
        """Derive the game setup (ring order, wonders, hands) based on the shared seed and live peers"""
        if self.shared_seed is None:
            raise RuntimeError("Shared seed not computed yet")

        seed = self.shared_seed
        k = len(self.live_peer_ids)

        ring_order = sorted(
            self.live_peer_ids,
            key=lambda pid: hashlib.sha256(seed + bytes([pid])).digest(),
        )

        ranked_wonders = sorted(
            WONDER_BOARDS,
            key=lambda name: hashlib.sha256(seed + name.encode("utf-8")).digest(),
        )[:k]

        wonders_by_seat: dict[int, dict] = {}
        for seat, board_name in enumerate(ranked_wonders):
            if self.use_both_sides:
                side_hash = hashlib.sha256(seed + board_name.encode("utf-8") + b"side").digest()
                side = "B" if (side_hash[-1] & 1) else "A"
            else:
                side = "A"
            wonders_by_seat[seat] = {"board": board_name, "side": side}

        selected_guilds = sorted(
            GUILD_CARDS,
            key=lambda name: hashlib.sha256(seed + name.encode("utf-8")).digest(),
        )[: k + 2]

        prng = SeededPRNG(seed)
        hands_by_age: dict[int, dict[int, list[str]]] = {}
        for age in (1, 2, 3):
            pool = list(decks_by_age.get(age, []))
            if age == 3:
                pool.extend(selected_guilds)
            shuffled = prng.shuffle(pool)
            age_hands: dict[int, list[str]] = {}
            for seat in range(k):
                start = seat * 7
                age_hands[seat] = shuffled[start : start + 7]
            hands_by_age[age] = age_hands

        my_seat = ring_order.index(self.my_peer_id)
        self.derived_state = {
            "ring_order": ring_order,
            "my_seat": my_seat,
            "left_neighbor_seat": (my_seat - 1) % k,
            "right_neighbor_seat": (my_seat + 1) % k,
            "wonders_by_seat": wonders_by_seat,
            "guilds": selected_guilds,
            "hands_by_age": hands_by_age,
        }
        return self.derived_state

    def verify_ring_confirm(self, sender_peer_id: int, payload: dict) -> bool:
        """Verify that the ring confirmation payload from a peer matches the derived state"""
        if not self.derived_state or sender_peer_id not in self.derived_state["ring_order"]:
            return False
        expected_seat = self.derived_state["ring_order"].index(sender_peer_id)
        expected_wonder = self.derived_state["wonders_by_seat"][expected_seat]
        return (
            payload.get("seat") == expected_seat
            and payload.get("wonder_board") == expected_wonder["board"]
            and payload.get("wonder_side") == expected_wonder["side"]
        )