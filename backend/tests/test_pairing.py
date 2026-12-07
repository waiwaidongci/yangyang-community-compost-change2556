"""Tests for the two-shed serial batch pairing workflow.

Covers the工单 invariants:
* lag window 6..24 and same-direction requirement;
* each change point used at most once and strictly order-preserving batches;
* lexicographic objective: max batches first, then min worst |lag-12|;
* locked labels survive late-record re-pairing and are never split;
* thread-safe concurrent labeling preserves batch order.
"""
import random
import threading

import pytest

from src.domain.fixture import sample_rows
from src.domain.pairing import (
    BatchIdConflict,
    ChangeEvent,
    LabelBoard,
    LockedPair,
    OrderViolation,
    PairRule,
    PairRuleViolation,
    SlotAlreadyLabeled,
    extract_weighing_events,
    recommend_pairs,
)
from src.domain import decision
from src.domain.contract import Parameters
from src.domain import algorithm

RULE = PairRule()


def ev(pairs):
    return [ChangeEvent(slot=s, direction=d) for s, d in pairs]


# --------------------------------------------------------------------------- #
# 基础规则
# --------------------------------------------------------------------------- #

def test_direction_aliases():
    assert ChangeEvent(10, "涨").direction == 1
    assert ChangeEvent(10, "DOWN").direction == -1
    assert ChangeEvent(10, "+1").direction == 1
    with pytest.raises(Exception):
        ChangeEvent(10, 0)


def test_rule_defaults_match_work_order():
    rule = PairRule()
    assert (rule.min_lag, rule.max_lag, rule.ideal_lag) == (6, 24, 12)
    assert rule.deviation(6) == 6
    assert rule.deviation(12) == 0
    assert rule.deviation(24) == 12
    with pytest.raises(Exception):
        PairRule(min_lag=20, max_lag=5, ideal_lag=12)
    with pytest.raises(Exception):
        PairRule(ideal_lag=30)


def test_empty_ledger_rejected():
    with pytest.raises(Exception):
        recommend_pairs([], ev([(1, 1)]))
    with pytest.raises(Exception):
        recommend_pairs(ev([(1, 1)]), [])


def test_duplicate_slots_rejected():
    with pytest.raises(Exception):
        recommend_pairs(ev([(10, 1), (10, -1)]), ev([(20, 1)]))


def test_lag_window_and_direction_gate():
    front = ev([(10, 1), (100, -1)])
    # 15/35 对 F10 的滞后分别为 5/25，越界；123 与 F100 方向相反；
    # 只有 F100(跌) -> R124(跌) 滞后 24 合法。
    rear = ev([(15, 1), (35, 1), (123, 1), (124, -1)])
    plan = recommend_pairs(front, rear, RULE)
    assert plan.batch_count == 1
    pair = plan.pairs[0]
    assert (pair.front.slot, pair.rear.slot) == (100, 124)
    assert pair.direction == -1
    assert [e.slot for e in plan.front_unmatched] == [10]
    assert {e.slot for e in plan.rear_unmatched} == {15, 35, 123}


def test_perfect_12_slots_all_batches():
    plan = recommend_pairs(
        ev([(20, 1), (40, 1), (60, -1), (80, -1)]),
        ev([(32, 1), (52, 1), (72, -1), (92, -1)]),
        RULE,
    )
    assert plan.batch_count == 4
    assert plan.max_cardinality == 4
    assert plan.worst_deviation == 0
    assert plan.bottleneck == 0
    assert [p.lag for p in plan.pairs] == [12, 12, 12, 12]
    assert [p.batch_no for p in plan.pairs] == ["B01", "B02", "B03", "B04"]


# --------------------------------------------------------------------------- #
# 目标字典序：批数优先，然后最小化最远偏差
# --------------------------------------------------------------------------- #

def test_bottleneck_objective_beats_wide_alternative():
    # F1=30 与 F2=42 共享 R2=54（对 F2 是理想 12 槽，对 F1 是 24 槽/偏差12）。
    # 最大批数=2 时，瓶颈最优配法是 F1->R1(lag6,dev6), F2->R2(lag12,dev0)，
    # 最远差 6；而 F1->R2 + F2->R3 等配法最远差 12。
    plan = recommend_pairs(
        ev([(30, 1), (42, 1)]),
        ev([(36, 1), (54, 1), (66, 1)]),
        RULE,
    )
    assert plan.batch_count == 2
    assert plan.worst_deviation == 6
    assert plan.bottleneck == 6
    assert [(p.front.slot, p.rear.slot, p.deviation) for p in plan.pairs] == [
        (30, 36, 6),
        (42, 54, 0),
    ]


def test_max_count_tradeoff_with_decoys():
    # 富台账：所有前点都能配上（6 批），但存在最远差 12 的满配方案；
    # 领班口径选出最远差 4 的方案。
    front = ev([(20, 1), (38, 1), (57, -1), (74, 1), (96, -1), (118, 1)])
    rear = ev([
        (28, 1), (44, 1), (50, 1),
        (63, -1), (69, -1), (81, -1),
        (80, 1), (86, 1), (98, 1),
        (102, -1), (108, -1), (120, -1),
        (130, 1), (142, 1),
    ])
    plan = recommend_pairs(front, rear, RULE)
    assert plan.batch_count == 6 == plan.max_cardinality
    assert plan.worst_deviation == 4
    assert plan.total_deviation == 4
    assert [(p.front.slot, p.rear.slot) for p in plan.pairs] == [
        (20, 28), (38, 50), (57, 69), (74, 86), (96, 108), (118, 130),
    ]
    # 保序：前槽与后槽都严格递增
    fs = [p.front.slot for p in plan.pairs]
    rs = [p.rear.slot for p in plan.pairs]
    assert fs == sorted(fs) and len(set(fs)) == len(fs)
    assert rs == sorted(rs) and len(set(rs)) == len(rs)


def test_each_point_used_at_most_once():
    front = ev([(10, 1), (12, 1), (14, 1)])
    rear = ev([(18, 1), (20, 1), (22, 1), (24, 1)])
    plan = recommend_pairs(front, rear, RULE)
    all_front = [p.front.slot for p in plan.pairs]
    all_rear = [p.rear.slot for p in plan.pairs]
    assert len(all_front) == len(set(all_front))
    assert len(all_rear) == len(set(all_rear))


@pytest.mark.parametrize("seed", range(60))
def test_matches_brute_force_lex_optimum(seed):
    """随机小实例与暴力枚举的字典序最优 (批数, 瓶颈, 总偏差) 一致。"""
    rng = random.Random(seed)
    mf, mr = rng.randint(1, 6), rng.randint(1, 6)
    fs = sorted(rng.sample(range(8, 130), mf))
    rs = sorted(rng.sample(range(8, 150), mr))
    front = ev(list(zip(fs, [rng.choice([1, -1]) for _ in fs])))
    rear = ev(list(zip(rs, [rng.choice([1, -1]) for _ in rs])))
    plan = recommend_pairs(front, rear, RULE)

    edges = []
    for i, f in enumerate(front):
        for j, r in enumerate(rear):
            if RULE.feasible(f, r):
                edges.append((i, j, RULE.deviation(RULE.lag(f.slot, r.slot))))

    best_key = None

    def dfs(k, last_i, last_j, chosen):
        nonlocal best_key
        if k == len(edges):
            count = len(chosen)
            bottleneck = max((e[2] for e in chosen), default=0)
            total = sum(e[2] for e in chosen)
            key = (-count, bottleneck, total)
            if best_key is None or key < best_key:
                best_key = key
            return
        dfs(k + 1, last_i, last_j, chosen)
        i, j, _ = edges[k]
        if i > last_i and j > last_j:
            dfs(k + 1, i, j, chosen + [edges[k]])

    dfs(0, -1, -1, [])
    assert (-plan.batch_count, plan.worst_deviation, plan.total_deviation) == best_key


# --------------------------------------------------------------------------- #
# 贴签板：锁定、晚到重配、并发
# --------------------------------------------------------------------------- #

def test_board_commit_and_readback():
    board = LabelBoard(RULE)
    rec = board.commit_pair("B01", 20, 32, 1, labeler="甲")
    assert rec.batch_no == "B01"
    assert board.batch_of_slot("front", 20) == "B01"
    assert board.batch_of_slot("rear", 32) == "B01"
    snap = board.snapshot()
    assert snap["batch_count"] == 1
    assert snap["batches"][0]["lag_slots"] == 12
    assert snap["batches"][0]["deviation_slots"] == 0


def test_board_rejects_slot_reuse_and_conflicts():
    board = LabelBoard(RULE)
    board.commit_pair("B01", 10, 22, 1)
    with pytest.raises(SlotAlreadyLabeled):
        board.commit_pair("B02", 10, 30, 1)
    with pytest.raises(SlotAlreadyLabeled):
        board.commit_pair("B02", 20, 22, 1)
    with pytest.raises(PairRuleViolation):
        board.commit_pair("B02", 20, 25, 1)  # lag 5 < 6
    with pytest.raises(BatchIdConflict):
        board.commit_pair("B01", 11, 23, 1)


def test_board_rejects_crossing_order():
    board = LabelBoard(RULE)
    # B01 前10->后34(lag24)；B02 前20->后26(lag6)：前槽递增而后槽回落，交叉
    board.commit_pair("B01", 10, 34, 1)
    with pytest.raises(OrderViolation):
        board.commit_pair("B02", 20, 26, 1)
    # 非交叉且窗口合法的提交应成功
    board.commit_pair("B02", 40, 52, 1)  # lag12
    assert board.snapshot()["batch_count"] == 2


def test_commit_is_idempotent_for_same_pair():
    board = LabelBoard(RULE)
    board.commit_pair("B01", 20, 32, 1)
    board.commit_pair("B01", 20, 32, 1)
    assert board.version == 1


def test_concurrent_labeling_preserves_order_and_uniqueness():
    front = ev([(20, 1), (38, 1), (57, -1), (74, 1), (96, -1), (118, 1)])
    rear = ev([(28, 1), (50, 1), (69, -1), (86, 1), (108, -1), (130, 1)])
    plan = recommend_pairs(front, rear, RULE)
    board = LabelBoard(RULE)
    barrier = threading.Barrier(len(plan.pairs))
    errors = []

    def worker(pair):
        try:
            barrier.wait()
            board.commit_pair(pair.batch_no, pair.front.slot, pair.rear.slot,
                              pair.direction, labeler="concurrent")
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(p,)) for p in plan.pairs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    snap = board.snapshot()
    assert snap["batch_count"] == len(plan.pairs) == 6
    assert board.version == 6
    batches = board.ordered_batches()
    assert [b.front_slot for b in batches] == sorted(b.front_slot for b in batches)
    assert [b.rear_slot for b in batches] == sorted(b.rear_slot for b in batches)


def test_concurrent_contest_for_same_slot_has_single_winner():
    board = LabelBoard(RULE)
    barrier = threading.Barrier(2)
    outcomes = {}

    def contest(no):
        barrier.wait()
        try:
            board.commit_pair(no, 200, 212, 1)
            outcomes[no] = "committed"
        except SlotAlreadyLabeled:
            outcomes[no] = "rejected"

    t1 = threading.Thread(target=contest, args=("B01",))
    t2 = threading.Thread(target=contest, args=("B02",))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sorted(outcomes.values()) == ["committed", "rejected"]
    assert board.snapshot()["batch_count"] == 1


def test_late_records_repair_carries_labels():
    front = ev([(20, 1), (38, 1), (57, -1)])
    rear = ev([(28, 1), (50, 1), (69, -1)])
    plan0 = recommend_pairs(front, rear, RULE)
    board = LabelBoard(RULE)
    board.commit_plan(plan0, labeler="接料员")
    assert board.snapshot()["batch_count"] == 3

    # 晚到一条新批次记录（前 150 / 后 162）
    late_front = front + ev([(150, 1)])
    late_rear = rear + ev([(162, 1)])
    plan1 = board.repare(late_front, late_rear)

    # 已贴的三对原样保留批号与槽对，且仍锁定
    locked = {(b.batch_no, b.front_slot, b.rear_slot) for b in board.locked_pairs()}
    for pair in plan1.pairs:
        if pair.locked:
            assert (pair.batch_no, pair.front.slot, pair.rear.slot) in locked
    assert plan1.batch_count == 4
    new = [p for p in plan1.pairs if not p.locked]
    assert [(p.front.slot, p.rear.slot, p.batch_no) for p in new] == [(150, 162, "B04")]

    # 补签新对之后板上共 4 批且顺序不乱
    board.commit_plan(plan1)
    snap = board.snapshot()
    assert snap["batch_count"] == 4
    batches = board.ordered_batches()
    assert [b.front_slot for b in batches] == [20, 38, 57, 150]
    assert [b.rear_slot for b in batches] == [28, 50, 69, 162]


def test_repair_never_splits_locked_pair_even_with_conflicting_late_edges():
    # 锁定 B01=(10,22) 后，晚到的近点试图改变其配对空间也不能拆对
    locked = [LockedPair("B01", 10, 22, 1)]
    front = ev([(10, 1), (40, 1)])
    rear = ev([(22, 1), (16, 1), (52, 1)])  # 16 是晚到的更早后棚点
    plan = recommend_pairs(front, rear, RULE, locked=locked)
    b01 = [p for p in plan.pairs if p.batch_no == "B01"]
    assert len(b01) == 1 and b01[0].locked
    assert (b01[0].front.slot, b01[0].rear.slot) == (10, 22)
    # 新增前点 40 与后点 52 配对；后点 16 无法与任何前点保序配对（10 已锁）
    others = [p for p in plan.pairs if not p.locked]
    assert [(p.front.slot, p.rear.slot) for p in others] == [(40, 52)]


# --------------------------------------------------------------------------- #
# 与获批日志管线的衔接
# --------------------------------------------------------------------------- #

def test_extract_weighing_events_from_approved_seed():
    rows = sample_rows()
    result = algorithm.evaluate(rows, Parameters(window_slots=9))
    # 种子的获批口径：留出确认比例 1.0，达到审核门槛 0.67
    handoff = decision.handoff(result)
    assert handoff["eligible"] is True
    assert result["metrics"]["holdout_confirmed_share"] >= 0.67

    events = extract_weighing_events(rows, window_slots=9)
    assert [e.direction for e in events] == [1, 1, -1]
    assert len(events) == 3
    assert all(e.strength and e.strength > 2.7 for e in events)
    # 槽号落在种子真实水平变化 44/90/133 附近（检测峰值允许窗口内抖动）
    slots = [e.slot for e in events]
    assert abs(slots[0] - 44) <= 3
    assert abs(slots[1] - 90) <= 3
    assert abs(slots[2] - 133) <= 3


def test_pure_repair_default_numbering_avoids_locked_ids():
    locked = [LockedPair("B02", 10, 22, 1)]
    plan = recommend_pairs(
        ev([(10, 1), (40, 1)]), ev([(22, 1), (52, 1)]), RULE, locked=locked
    )
    ids = [p.batch_no for p in plan.pairs]
    assert len(ids) == len(set(ids))
    by_front = {p.front.slot: p for p in plan.pairs}
    assert by_front[10].batch_no == "B02" and by_front[10].locked
    assert by_front[40].batch_no == "B01" and not by_front[40].locked


def test_plan_serialization_and_markdown_readback():
    plan = recommend_pairs(ev([(20, 1)]), ev([(32, 1)]), RULE)
    payload = plan.to_dict()
    assert payload["summary"]["batch_count"] == 1
    assert payload["summary"]["worst_deviation_slots"] == 0
    assert payload["pairs"][0]["batch_no"] == "B01"
    md = plan.to_markdown()
    assert "B01" in md and "前棚槽" in md and "认出批次：**1**" in md
