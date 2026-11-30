from .constants import PeerState

ALLOWED_TRANSITIONS: dict[PeerState, set[PeerState]] = {
    PeerState.IDLE: {PeerState.LOBBY_SEARCHING, PeerState.ABORTED},
    PeerState.LOBBY_SEARCHING: {PeerState.IDLE, PeerState.INIT, PeerState.ABORTED},
    PeerState.INIT: {PeerState.DISCOVERING, PeerState.ABORTED},
    PeerState.DISCOVERING: {PeerState.SEEDING, PeerState.ABORTED},
    PeerState.SEEDING: {PeerState.DEALT, PeerState.ABORTED},
    PeerState.DEALT: {PeerState.AGE_END, PeerState.ABORTED},
    PeerState.AGE_END: {PeerState.DEALT, PeerState.SCORING, PeerState.ABORTED},
    PeerState.SCORING: {PeerState.DONE, PeerState.ABORTED},
    PeerState.DONE: set(),
    PeerState.ABORTED: set(),
}


class PeerStateMachine:
    def __init__(self, initial_state: PeerState = PeerState.IDLE) -> None:
        self.state = initial_state
        self.abort_reason: str | None = None

    def transition(self, target: PeerState) -> bool:
        if target in ALLOWED_TRANSITIONS.get(self.state, set()):
            self.state = target
            return True
        return False

    def abort(self, reason: str) -> None:
        if self.state not in {PeerState.DONE, PeerState.ABORTED}:
            self.abort_reason = reason
            self.state = PeerState.ABORTED