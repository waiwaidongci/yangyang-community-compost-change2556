"""In-process labeling board registry for the pairing API.

The domain ``LabelBoard`` is thread-safe; this registry owns one board per
pairing session and remembers the latest recommendation for readback.
The API process is the only writer; concurrent HTTP label commits are
serialized inside each board's reentrant lock.
"""
import threading
import uuid

from src.domain.pairing import (
    ChangeEvent,
    LabelBoard,
    PairRule,
    PairingPlan,
)


def build_rule(rule_in) -> PairRule:
    if rule_in is None:
        return PairRule()
    return PairRule(
        min_lag=rule_in.min_lag,
        max_lag=rule_in.max_lag,
        ideal_lag=rule_in.ideal_lag,
    )


def build_events(items) -> list[ChangeEvent]:
    return [
        ChangeEvent(
            slot=item.slot,
            direction=item.direction,
            source=item.source,
            strength=item.strength,
            event_id=item.event_id,
        )
        for item in items
    ]


class BoardRegistry:
    def __init__(self) -> None:
        self._boards: dict[uuid.UUID, LabelBoard] = {}
        self._last_plans: dict[uuid.UUID, PairingPlan] = {}
        self._lock = threading.Lock()

    def create(self, rule: PairRule | None = None) -> tuple[uuid.UUID, LabelBoard]:
        board_id = uuid.uuid4()
        board = LabelBoard(rule or PairRule())
        with self._lock:
            self._boards[board_id] = board
        return board_id, board

    def get(self, board_id: uuid.UUID) -> LabelBoard | None:
        with self._lock:
            return self._boards.get(board_id)

    def remember(self, board_id: uuid.UUID, plan: PairingPlan) -> None:
        with self._lock:
            self._last_plans[board_id] = plan

    def last_plan(self, board_id: uuid.UUID) -> PairingPlan | None:
        with self._lock:
            return self._last_plans.get(board_id)


registry = BoardRegistry()
