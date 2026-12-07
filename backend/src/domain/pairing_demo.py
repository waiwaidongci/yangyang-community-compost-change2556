"""Deterministic two-shed demo ledger for the pairing workflow.

仓库快照自带的 ``xiaopu-yard-shift-X14.csv`` 是单棚（称重通道）180 槽日志，
其获批口径的留出确认称重变点可由 :func:`x14_approved_events` 直接复算。
两棚串联配对需要前后两份变点台账；这里给出与工单口径一致的确定性示例台账
（6 个前棚变点、14 个后棚变点，含诱饵点与竞争边），用于回读演示、
接口自检和脚本报告。所有槽号/方向均为固定数据，求解结果可复现。
"""
from __future__ import annotations

from src.domain.pairing import (
    ChangeEvent,
    PairRule,
    PairingPlan,
    recommend_pairs,
)

CANONICAL_RULE = PairRule(min_lag=6, max_lag=24, ideal_lag=12)

# 前棚（进料棚）获批日志中的留出确认称重变点：(槽号, 方向)
CANONICAL_FRONT = [
    (20, 1, "demo:front-ledger-01"),
    (38, 1, "demo:front-ledger-02"),
    (57, -1, "demo:front-ledger-03"),
    (74, 1, "demo:front-ledger-04"),
    (96, -1, "demo:front-ledger-05"),
    (118, 1, "demo:front-ledger-06"),
]

# 后棚（接料棚）获批日志中的留出确认称重变点；包含同窗口内的诱饵/竞争点
CANONICAL_REAR = [
    (28, 1, "demo:rear-ledger-01"),
    (44, 1, "demo:rear-ledger-02"),
    (50, 1, "demo:rear-ledger-03"),
    (63, -1, "demo:rear-ledger-04"),
    (69, -1, "demo:rear-ledger-05"),
    (81, -1, "demo:rear-ledger-06"),
    (80, 1, "demo:rear-ledger-07"),
    (86, 1, "demo:rear-ledger-08"),
    (98, 1, "demo:rear-ledger-09"),
    (102, -1, "demo:rear-ledger-10"),
    (108, -1, "demo:rear-ledger-11"),
    (120, -1, "demo:rear-ledger-12"),
    (130, 1, "demo:rear-ledger-13"),
    (142, 1, "demo:rear-ledger-14"),
]

# 晚到记录（重配演示用）：新增一批的前后两点
LATE_FRONT = [(150, 1, "demo:late-front-07")]
LATE_REAR = [(162, 1, "demo:late-rear-15")]


def _events(ledger) -> list[ChangeEvent]:
    return [
        ChangeEvent(slot=slot, direction=direction, source=source, event_id=source)
        for slot, direction, source in ledger
    ]


def canonical_front() -> list[ChangeEvent]:
    return _events(CANONICAL_FRONT)


def canonical_rear() -> list[ChangeEvent]:
    return _events(CANONICAL_REAR)


def canonical_plan(rule: PairRule | None = None) -> PairingPlan:
    """对标准示例台账求字典序最优配法。"""
    return recommend_pairs(canonical_front(), canonical_rear(), rule or CANONICAL_RULE)


def x14_approved_events(window_slots: int = 9) -> list[ChangeEvent]:
    """从仓库自带种子日志复算获批口径的称重留出确认变点。"""
    from src.domain.fixture import sample_rows
    from src.domain.pairing import extract_weighing_events

    return extract_weighing_events(sample_rows(), window_slots=window_slots)
