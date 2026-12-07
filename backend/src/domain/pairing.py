"""Two-shed serial material-change batch pairing.

工单语义（两棚串联换料）
------------------------
* 输入是两份**已获批日志**里经留出确认的称重变点：前棚（进料侧）与后棚（接料侧）
  各自的变点台账，每个点带槽号与升降方向（``+1`` 同涨 / ``-1`` 同跌）。
* 只有满足下列条件的两点才允许配对：

  - 后棚槽号晚于前棚 ``min_lag..max_lag``（默认 6..24 槽）；
  - 两边方向一致（同涨或同跌）。
* 每个变点至多使用一次；配对按前棚槽号排序后，后棚槽号必须严格递增
  （批序不颠倒、配对不交叉）。
* 目标是字典序：

  1. 接料员：配对批数最大化（尽量认全批次）；
  2. 领班：在最大批数的配法里，让 ``max |lag - ideal_lag|`` 最小，
     即偏得最远的一批也尽量靠近平常的 12 槽；
  3. 再最小化总偏差，最后以槽号序列做确定性兜底。

贴签与晚到记录
--------------
``LabelBoard`` 维护“槽号 → 批号”的贴签状态：同一批号的两个槽一旦贴签即成为
**锁定对**，重配时强制保留、绝不拆对，批号原样携带。晚到记录并入全量台账后，
``LabelBoard.repare`` 以锁定对为锚点重配其余点。所有状态变更在一把可重入锁内
原子完成，并校验不交叉顺序，因此并发贴签也守得住批序。

本模块只依赖标准库，可被 API、脚本和测试直接使用。
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Callable, Iterable, Sequence

__all__ = [
    "ChangeEvent",
    "PairRule",
    "BatchPair",
    "PairingPlan",
    "LockedPair",
    "LabeledBatch",
    "LabelBoard",
    "PairingError",
    "PairingInputError",
    "PairRuleViolation",
    "OrderViolation",
    "SlotAlreadyLabeled",
    "BatchIdConflict",
    "normalize_direction",
    "recommend_pairs",
    "pair_two_sheds",
    "repare_with_labels",
    "extract_weighing_events",
]


# --------------------------------------------------------------------------- #
# 基础数据结构
# --------------------------------------------------------------------------- #

class PairingError(ValueError):
    """配对域错误基类。"""


class PairingInputError(PairingError):
    """输入台账不合法（空、重复槽号、方向无法识别等）。"""


class PairRuleViolation(PairingError):
    """贴签/锁定的一对不满足滞后窗口或方向规则。"""


class OrderViolation(PairingError):
    """并发贴签或重配会破坏批序（配对交叉 / 槽序颠倒）。"""


class SlotAlreadyLabeled(PairingError):
    """同一槽号已贴过另一个批号。"""


class BatchIdConflict(PairingError):
    """同一批号被贴到不同的槽对。"""


_DIRECTION_ALIASES = {
    1: 1,
    -1: -1,
    "1": 1,
    "-1": -1,
    "+1": 1,
    "+": 1,
    "-": -1,
    "up": 1,
    "ups": 1,
    "rise": 1,
    "rising": 1,
    "increase": 1,
    "increased": 1,
    "high": 1,
    "涨": 1,
    "上涨": 1,
    "上升": 1,
    "升": 1,
    "走高": 1,
    "跌": -1,
    "下跌": -1,
    "下降": -1,
    "降": -1,
    "走低": -1,
    "down": -1,
    "downs": -1,
    "fall": -1,
    "falling": -1,
    "decrease": -1,
    "decreased": -1,
    "low": -1,
}


def normalize_direction(value: object) -> int:
    """把 ``+1/-1``、``"up"/"down"``、``"涨"/"跌"`` 等归一为 ±1。"""
    if isinstance(value, bool):  # bool 是 int 子类，显式拒绝歧义
        raise PairingInputError(f"direction must be +/-1, got bool: {value!r}")
    if isinstance(value, (int, float)):
        if int(value) == value and int(value) in (1, -1):
            return int(value)
        raise PairingInputError(f"direction must be +1 or -1, got {value!r}")
    if isinstance(value, str):
        key = value.strip().lower()
        if key in _DIRECTION_ALIASES:
            return _DIRECTION_ALIASES[key]
        # 容忍 “+1kg” 之类带单位的写法
        stripped = key.replace(" ", "")
        for token, mapped in (("+1", 1), ("-1", -1), ("up", 1), ("down", -1),
                             ("涨", 1), ("跌", -1)):
            if token in stripped:
                return mapped
    raise PairingInputError(f"unrecognized direction: {value!r}")


@dataclass(frozen=True)
class ChangeEvent:
    """一个经留出确认的称重变点。"""

    slot: int
    direction: int
    source: str = ""
    strength: float | None = None
    event_id: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.slot, int) or isinstance(self.slot, bool):
            raise PairingInputError("event slot must be an integer")
        if not 1 <= self.slot <= 99999:
            raise PairingInputError(f"event slot out of range: {self.slot}")
        object.__setattr__(self, "direction", normalize_direction(self.direction))

    def to_dict(self) -> dict:
        return {
            "slot": self.slot,
            "direction": "up" if self.direction > 0 else "down",
            "direction_sign": self.direction,
            "source": self.source,
            "strength": self.strength,
            "event_id": self.event_id,
        }


@dataclass(frozen=True)
class PairRule:
    """配对窗口与常态滞后（默认即工单口径：晚 6–24 槽，常态 12 槽）。"""

    min_lag: int = 6
    max_lag: int = 24
    ideal_lag: int = 12

    def __post_init__(self) -> None:
        for name in ("min_lag", "max_lag", "ideal_lag"):
            value = getattr(self, name)
            if not isinstance(value, int) or isinstance(value, bool):
                raise PairingInputError(f"{name} must be an integer")
        if self.min_lag < 0:
            raise PairingInputError("min_lag must be >= 0")
        if self.max_lag < self.min_lag:
            raise PairingInputError("max_lag must be >= min_lag")
        if not self.min_lag <= self.ideal_lag <= self.max_lag:
            raise PairingInputError("ideal_lag must lie within [min_lag, max_lag]")

    def lag(self, front_slot: int, rear_slot: int) -> int:
        return rear_slot - front_slot

    def deviation(self, lag: int) -> int:
        return abs(lag - self.ideal_lag)

    def feasible(self, front: ChangeEvent, rear: ChangeEvent) -> bool:
        lag = self.lag(front.slot, rear.slot)
        return (
            self.min_lag <= lag <= self.max_lag
            and front.direction == rear.direction
        )

    @property
    def deviation_upper(self) -> int:
        """可行滞后范围内相对 ideal 的最大可能偏差。"""
        return max(
            abs(self.min_lag - self.ideal_lag),
            abs(self.max_lag - self.ideal_lag),
        )

    def to_dict(self) -> dict:
        return {
            "min_lag": self.min_lag,
            "max_lag": self.max_lag,
            "ideal_lag": self.ideal_lag,
            "lag_unit": "slots",
        }


@dataclass(frozen=True)
class BatchPair:
    """一对已配批次（批号按批序给出；锁定对携带贴签状态）。"""

    batch_no: str
    front: ChangeEvent
    rear: ChangeEvent
    lag: int
    deviation: int
    direction: int
    locked: bool = False

    @classmethod
    def build(cls, batch_no: str, front: ChangeEvent, rear: ChangeEvent,
             rule: PairRule, locked: bool = False) -> "BatchPair":
        lag = rule.lag(front.slot, rear.slot)
        return cls(
            batch_no=str(batch_no),
            front=front,
            rear=rear,
            lag=lag,
            deviation=rule.deviation(lag),
            direction=front.direction,
            locked=locked,
        )

    def to_dict(self) -> dict:
        return {
            "batch_no": self.batch_no,
            "front_slot": self.front.slot,
            "rear_slot": self.rear.slot,
            "lag_slots": self.lag,
            "deviation_slots": self.deviation,
            "direction": "up" if self.direction > 0 else "down",
            "front_source": self.front.source,
            "rear_source": self.rear.source,
            "front_event_id": self.front.event_id,
            "rear_event_id": self.rear.event_id,
            "label_locked": self.locked,
        }


@dataclass(frozen=True)
class LockedPair:
    """已经贴签、不可拆对的锚点。"""

    batch_no: str
    front_slot: int
    rear_slot: int
    direction: int = 0
    labeler: str | None = None

    @classmethod
    def from_pair(cls, pair: BatchPair, labeler: str | None = None) -> "LockedPair":
        return cls(pair.batch_no, pair.front.slot, pair.rear.slot,
                   pair.direction, labeler)

    def to_dict(self) -> dict:
        return {
            "batch_no": self.batch_no,
            "front_slot": self.front_slot,
            "rear_slot": self.rear_slot,
            "direction": "up" if self.direction > 0 else ("down" if self.direction < 0 else None),
            "labeler": self.labeler,
        }


@dataclass(frozen=True)
class LabeledBatch:
    """贴签板上的一条已贴批号记录。"""

    batch_no: str
    front_slot: int
    rear_slot: int
    direction: int
    labeler: str | None
    version: int


# --------------------------------------------------------------------------- #
# 输入规整
# --------------------------------------------------------------------------- #

def _coerce_events(events: Iterable[ChangeEvent | dict], side: str) -> list[ChangeEvent]:
    result: list[ChangeEvent] = []
    seen: set[int] = set()
    for index, raw in enumerate(events):
        if isinstance(raw, ChangeEvent):
            event = raw
        elif isinstance(raw, dict):
            try:
                event = ChangeEvent(
                    slot=int(raw["slot"]),
                    direction=raw.get("direction", raw.get("dir", 0)),
                    source=str(raw.get("source", raw.get("log", raw.get("shed", "")))),
                    strength=raw.get("strength"),
                    event_id=raw.get("event_id") or raw.get("id"),
                )
            except KeyError as exc:
                raise PairingInputError(f"{side} event #{index} missing 'slot'") from exc
        else:
            raise PairingInputError(f"{side} events must be ChangeEvent or dict, got {type(raw)!r}")
        if event.slot in seen:
            raise PairingInputError(f"{side} has duplicate change-point slot {event.slot}")
        seen.add(event.slot)
        result.append(event)
    result.sort(key=lambda e: e.slot)
    return result


def _order_check(anchors: Sequence[tuple[int, int, str]]) -> None:
    """校验 (前槽, 后槽, 批号) 序列按前槽排序后后槽严格递增且无重复槽。"""
    ordered = sorted(anchors, key=lambda item: item[0])
    front_seen: set[int] = set()
    rear_seen: set[int] = set()
    last_rear: int | None = None
    for front_slot, rear_slot, batch_no in ordered:
        if front_slot in front_seen:
            raise OrderViolation(f"batch {batch_no}: front slot {front_slot} reused")
        if rear_slot in rear_seen:
            raise OrderViolation(f"batch {batch_no}: rear slot {rear_slot} reused")
        front_seen.add(front_slot)
        rear_seen.add(rear_slot)
        if last_rear is not None and rear_slot <= last_rear:
            raise OrderViolation(
                f"batch order crossed: front {front_slot} pairs rear {rear_slot}, "
                f"previous rear {last_rear}"
            )
        last_rear = rear_slot


# --------------------------------------------------------------------------- #
# 核心：字典序最优的保序配对 DP
# --------------------------------------------------------------------------- #

@dataclass
class _State:
    """前缀 DP 状态：批数最大、总偏差最小、槽号序列字典序最小。"""

    count: int = 0
    cost: int = 0
    seq: tuple[tuple[int, int], ...] = field(default_factory=tuple)

    def rank_key(self) -> tuple[int, int, tuple[tuple[int, int], ...]]:
        # 比较时把 count/cost 的方向翻成“越小越优”
        return (-self.count, self.cost, self.seq)


def _best_ordered_matching(
    front: Sequence[ChangeEvent],
    rear: Sequence[ChangeEvent],
    rule: PairRule,
    dev_cap: int | None = None,
    forced: Sequence[tuple[int, int]] = (),
) -> _State:
    """在保序约束下求最优匹配。

    ``dev_cap`` 限制每条边的 ``|lag-ideal|``；``forced`` 是必须包含的
    ``(front_index, rear_index)`` 锚点（已按序、互不交叉）。带强制锚点时，
    DP 会把锚点作为不可跳过的转移处理。
    """
    m, n = len(front), len(rear)
    forced_set = set(forced)
    forced_order = sorted(forced)

    # 预计算可行边与代价。瓶颈上限只约束自由边；已贴签的强制锚点始终保留
    # （锁定对的偏差计入回读，但不能因瓶颈搜索阈值而被拆掉）。
    edge_ok: dict[tuple[int, int], int] = {}
    for i, f in enumerate(front):
        for j, r in enumerate(rear):
            lag = rule.lag(f.slot, r.slot)
            if rule.min_lag <= lag <= rule.max_lag and f.direction == r.direction:
                dev = rule.deviation(lag)
                if dev_cap is None or dev <= dev_cap or (i, j) in forced_set:
                    edge_ok[(i, j)] = dev

    # 强制锚点必须满足配对规则（方向/窗口）且自洽
    for key in forced_order:
        if key not in edge_ok:
            i, j = key
            raise PairRuleViolation(
                f"locked anchor front#{i} slot={front[i].slot} / rear#{j} "
                f"slot={rear[j].slot} is not a feasible pairing under {rule.to_dict()}"
            )
    for a, b in zip(forced_order, forced_order[1:]):
        if not (a[0] < b[0] and a[1] < b[1]):
            raise OrderViolation("forced anchors must be strictly order-preserving")

    empty = _State()
    # dp[i][j]：只使用 front[:i]、rear[:j] 的最优状态
    dp: list[list[_State]] = [[empty for _ in range(n + 1)] for _ in range(m + 1)]

    def better(candidate: _State, current: _State) -> _State:
        return candidate if candidate.rank_key() < current.rank_key() else current

    for i in range(m + 1):
        for j in range(n + 1):
            if i == 0 and j == 0:
                dp[0][0] = empty
                continue
            best = empty
            if i > 0:
                best = better(dp[i - 1][j], best)  # 跳过前棚第 i-1 点
            if j > 0:
                best = better(dp[i][j - 1], best)  # 跳过后棚第 j-1 点
            if i > 0 and j > 0:
                key = (i - 1, j - 1)
                if key in edge_ok:
                    prev = dp[i - 1][j - 1]
                    candidate = _State(
                        count=prev.count + 1,
                        cost=prev.cost + edge_ok[key],
                        seq=prev.seq + (key,),
                    )
                    best = better(candidate, best)
            dp[i][j] = best

    result = dp[m][n]

    if forced_set:
        chosen = set(result.seq)
        missing = [key for key in forced_order if key not in chosen]
        if missing:
            # 标准 DP 可能为了整体更优而绕开强制锚点；带锚点重算分段 DP。
            return _forced_matching(front, rear, edge_ok, forced_order)
        # 若 DP 自然包含全部锚点，结果即满足要求（锚点边代价已计入）。
    return result


def _forced_matching(
    front: Sequence[ChangeEvent],
    rear: Sequence[ChangeEvent],
    edge_ok: dict[tuple[int, int], int],
    forced_order: Sequence[tuple[int, int]],
) -> _State:
    """以强制锚点为界分段求最优，再拼接（锚点之间互不交叉）。"""
    segments_f: list[tuple[int, int]] = []
    segments_r: list[tuple[int, int]] = []
    prev_i = -1
    prev_j = -1
    for i, j in forced_order + [(len(front), len(rear))]:
        segments_f.append((prev_i + 1, i))
        segments_r.append((prev_j + 1, j))
        prev_i, prev_j = i, j

    total_seq: tuple[tuple[int, int], ...] = ()
    total_cost = 0
    total_count = 0
    for (f_lo, f_hi), (r_lo, r_hi) in zip(segments_f, segments_r):
        sub_f = front[f_lo:f_hi]
        sub_r = rear[r_lo:r_hi]
        sub_edges = {
            (i - f_lo, j - r_lo): dev
            for (i, j), dev in edge_ok.items()
            if f_lo <= i < f_hi and r_lo <= j < r_hi
        }
        sub = _segment_dp(sub_f, sub_r, sub_edges)
        shifted = tuple((i + f_lo, j + r_lo) for i, j in sub.seq)
        total_seq = total_seq + shifted
        total_cost += sub.cost
        total_count += sub.count

    # 锚点本身作为必含边并入，按全局索引排序后即为保序链
    all_keys = sorted(set(total_seq) | set(forced_order))
    merged_cost = sum(edge_ok[k] for k in all_keys)
    return _State(count=len(all_keys), cost=merged_cost, seq=tuple(all_keys))


def _segment_dp(
    front: Sequence[ChangeEvent],
    rear: Sequence[ChangeEvent],
    edge_ok: dict[tuple[int, int], int],
) -> _State:
    """单段网格 DP（无强制点）。"""
    m, n = len(front), len(rear)
    dp = [[_State() for _ in range(n + 1)] for _ in range(m + 1)]

    def better(candidate: _State, current: _State) -> _State:
        return candidate if candidate.rank_key() < current.rank_key() else current

    for i in range(m + 1):
        for j in range(n + 1):
            if i == 0 and j == 0:
                continue
            best = _State()
            if i > 0:
                best = better(dp[i - 1][j], best)
            if j > 0:
                best = better(dp[i][j - 1], best)
            key = (i - 1, j - 1)
            if key in edge_ok:
                prev = dp[i - 1][j - 1]
                candidate = _State(prev.count + 1, prev.cost + edge_ok[key],
                                   prev.seq + (key,))
                best = better(candidate, best)
            dp[i][j] = best
    return dp[m][n]


# --------------------------------------------------------------------------- #
# 推荐配法
# --------------------------------------------------------------------------- #

def _assign_numbers(pairs_keys: Sequence[tuple[int, int]],
                    front: Sequence[ChangeEvent], rear: Sequence[ChangeEvent],
                    rule: PairRule,
                    numbering: Callable[[int], str] | None,
                    locked_keys: dict[tuple[int, int], str] | None = None
                    ) -> list[BatchPair]:
    """按前棚槽号顺序（即批序）生成 BatchPair；锁定对沿用原批号。"""
    ordered = sorted(pairs_keys, key=lambda key: front[key[0]].slot)
    locked_keys = locked_keys or {}
    result: list[BatchPair] = []
    for order, key in enumerate(ordered, start=1):
        i, j = key
        if key in locked_keys:
            batch_no = locked_keys[key]
            locked = True
        elif numbering is not None:
            batch_no = numbering(order)
            locked = False
        else:
            batch_no = f"B{order:02d}"
            locked = False
        result.append(BatchPair.build(batch_no, front[i], rear[j], rule, locked=locked))
    return result


@dataclass
class PairingPlan:
    """一次推荐的完整回读结果。"""

    pairs: list[BatchPair]
    front: list[ChangeEvent]
    rear: list[ChangeEvent]
    rule: PairRule
    max_cardinality: int
    bottleneck: int
    total_deviation: int
    objective: dict = field(default_factory=dict)
    note: str = ""

    @property
    def batch_count(self) -> int:
        return len(self.pairs)

    @property
    def worst_deviation(self) -> int:
        return max((p.deviation for p in self.pairs), default=0)

    @property
    def worst_pairs(self) -> list[BatchPair]:
        worst = self.worst_deviation
        return [p for p in self.pairs if p.deviation == worst]

    @property
    def front_matched_slots(self) -> set[int]:
        return {p.front.slot for p in self.pairs}

    @property
    def rear_matched_slots(self) -> set[int]:
        return {p.rear.slot for p in self.pairs}

    @property
    def front_unmatched(self) -> list[ChangeEvent]:
        used = self.front_matched_slots
        return [e for e in self.front if e.slot not in used]

    @property
    def rear_unmatched(self) -> list[ChangeEvent]:
        used = self.rear_matched_slots
        return [e for e in self.rear if e.slot not in used]

    def readback_rows(self) -> list[dict]:
        """逐批回读行：批号 / 前棚槽 / 后棚槽 / 滞后 / 离 12 差 / 方向 / 贴签状态。"""
        return [p.to_dict() for p in self.pairs]

    def summary(self) -> dict:
        return {
            "rule": self.rule.to_dict(),
            "batch_count": self.batch_count,
            "max_cardinality": self.max_cardinality,
            "worst_deviation_slots": self.worst_deviation,
            "worst_lags_slots": sorted({p.lag for p in self.worst_pairs}),
            "worst_batch_nos": [p.batch_no for p in self.worst_pairs],
            "total_deviation_slots": self.total_deviation,
            "front_event_count": len(self.front),
            "rear_event_count": len(self.rear),
            "front_unmatched_slots": [e.slot for e in self.front_unmatched],
            "rear_unmatched_slots": [e.slot for e in self.rear_unmatched],
            "objective": self.objective,
            "note": self.note,
        }

    def to_dict(self) -> dict:
        return {"summary": self.summary(), "pairs": self.readback_rows()}

    def to_markdown(self, title: str = "两棚串联换料 · 配法回读") -> str:
        lines = [
            f"# {title}",
            "",
            f"- 配对窗口：后棚晚 **{self.rule.min_lag}–{self.rule.max_lag}** 槽；"
            f"常态滞后 **{self.rule.ideal_lag}** 槽；方向须同涨/同跌。",
            f"- 前棚变点 {len(self.front)} 个，后棚变点 {len(self.rear)} 个。",
            f"- 认出批次：**{self.batch_count}** 批（最大可配批数 {self.max_cardinality}）。",
            f"- 最远一批偏离常态：**{self.worst_deviation}** 槽"
            f"（瓶颈最优值 {self.bottleneck}，总偏差 {self.total_deviation} 槽）。",
        ]
        if self.front_unmatched:
            lines.append(f"- 前棚未配槽：{', '.join(map(str, (e.slot for e in self.front_unmatched)))}")
        if self.rear_unmatched:
            lines.append(f"- 后棚未配槽：{', '.join(map(str, (e.slot for e in self.rear_unmatched)))}")
        lines += [
            "",
            "| 批号 | 前棚槽 | 后棚槽 | 滞后(槽) | 距12(槽) | 方向 | 贴签 |",
            "|---|---:|---:|---:|---:|---|---|",
        ]
        for p in self.pairs:
            lines.append(
                f"| {p.batch_no} | {p.front.slot} | {p.rear.slot} | {p.lag} | "
                f"{p.deviation} | {'同涨↑' if p.direction > 0 else '同跌↓'} | "
                f"{'已贴锁定' if p.locked else '待贴'} |"
            )
        if self.note:
            lines += ["", f"> {self.note}"]
        return "\n".join(lines)


def recommend_pairs(
    front: Iterable[ChangeEvent | dict],
    rear: Iterable[ChangeEvent | dict],
    rule: PairRule | None = None,
    *,
    numbering: Callable[[int], str] | None = None,
    locked: Sequence[LockedPair | BatchPair] | None = None,
) -> PairingPlan:
    """计算字典序最优配法。

    步骤：(1) 全边求最大保序匹配批数 ``C*``；(2) 二分最小瓶颈 ``B*``
    （边代价 = ``|lag-ideal|``），使代价 ≤ ``B*`` 时仍能配出 ``C*`` 批；
    (3) 在 ``B*`` 限制下求批数最大、总偏差最小、槽号序列字典序最小的配法。
    传入 ``locked`` 时，已贴签对作为强制锚点保留其批号（晚到重配）。
    """
    rule = rule or PairRule()
    front_events = _coerce_events(front, "front")
    rear_events = _coerce_events(rear, "rear")
    if not front_events or not rear_events:
        raise PairingInputError("both sheds must provide at least one confirmed weighing change point")

    locked_pairs = _normalize_locked(locked, front_events, rear_events, rule)
    locked_keys: dict[tuple[int, int], str] = {}
    forced_index_keys: list[tuple[int, int]] = []
    order_anchors: list[tuple[int, int, str]] = []
    for lp in locked_pairs:
        fi = _find_event_index(front_events, lp.front_slot, lp.direction)
        rj = _find_event_index(rear_events, lp.rear_slot, lp.direction)
        key = (fi, rj)
        locked_keys[key] = lp.batch_no
        forced_index_keys.append(key)
        order_anchors.append((front_events[fi].slot, rear_events[rj].slot, lp.batch_no))
    if order_anchors:
        _order_check(order_anchors)

    # 1) 最大批数（锚点存在时用带锚点 DP；锚点外的自由点同样求最大）
    full = _best_ordered_matching(
        front_events, rear_events, rule, dev_cap=None, forced=forced_index_keys
    )
    c_star = full.count

    # 2) 二分最小瓶颈
    upper = rule.deviation_upper
    lo, hi = 0, upper
    while lo < hi:
        mid = (lo + hi) // 2
        state = _best_ordered_matching(
            front_events, rear_events, rule, dev_cap=mid, forced=forced_index_keys
        )
        if state.count >= c_star:
            hi = mid
        else:
            lo = mid + 1
    bottleneck = lo

    # 3) 瓶颈限制下的最优最终配法
    best = _best_ordered_matching(
        front_events, rear_events, rule, dev_cap=bottleneck, forced=forced_index_keys
    )
    if numbering is None and locked_pairs:
        # 纯函数携带锁定对时，新批号也要避开已贴的批号字符串
        used_ids = {lp.batch_no for lp in locked_pairs}
        counter = 0

        def numbering(_order: int) -> str:
            nonlocal counter
            while True:
                counter += 1
                candidate = f"B{counter:02d}"
                if candidate not in used_ids:
                    used_ids.add(candidate)
                    return candidate

    pairs = _assign_numbers(
        best.seq, front_events, rear_events, rule, numbering, locked_keys
    )
    # 安全断言：目标批数不变
    assert len(pairs) == c_star, (len(pairs), c_star)
    # 全局瓶颈包含已贴签锁定对（其偏差不可改变）；二分得到的只是自由边瓶颈。
    global_bottleneck = max((p.deviation for p in pairs), default=0)
    locked_worst = max((p.deviation for p in pairs if p.locked), default=0)

    return PairingPlan(
        pairs=pairs,
        front=front_events,
        rear=rear_events,
        rule=rule,
        max_cardinality=c_star,
        bottleneck=global_bottleneck,
        total_deviation=sum(p.deviation for p in pairs),
        objective={
            "lexicographic": ["max_batch_count", "min_max_abs_lag_minus_ideal",
                               "min_total_abs_deviation", "lexicographic_slot_sequence"],
            "ideal_lag": rule.ideal_lag,
            "free_edge_bottleneck": bottleneck,
            "locked_worst_deviation": locked_worst,
            "bottleneck_search_range": [0, upper],
        },
        note="批数优先；同批数下最小化最远批次距常态12槽的偏差。",
    )


# 语义别名，便于不同调用方引用
pair_two_sheds = recommend_pairs


def _normalize_locked(
    locked: Sequence[LockedPair | BatchPair] | None,
    front: Sequence[ChangeEvent],
    rear: Sequence[ChangeEvent],
    rule: PairRule,
) -> list[LockedPair]:
    if not locked:
        return []
    result: list[LockedPair] = []
    for item in locked:
        if isinstance(item, BatchPair):
            lp = LockedPair.from_pair(item)
        elif isinstance(item, LockedPair):
            lp = item
        elif isinstance(item, dict):
            lp = LockedPair(
                batch_no=str(item["batch_no"]),
                front_slot=int(item["front_slot"]),
                rear_slot=int(item["rear_slot"]),
                direction=normalize_direction(item.get("direction", 0)),
                labeler=item.get("labeler"),
            )
        else:
            raise PairingInputError(f"unsupported locked pair: {type(item)!r}")
        lag = rule.lag(lp.front_slot, lp.rear_slot)
        if not (rule.min_lag <= lag <= rule.max_lag):
            raise PairRuleViolation(
                f"locked batch {lp.batch_no}: lag {lag} outside "
                f"[{rule.min_lag},{rule.max_lag}]"
            )
        result.append(lp)
    _order_check([(lp.front_slot, lp.rear_slot, lp.batch_no) for lp in result])
    return result


def _find_event_index(events: Sequence[ChangeEvent], slot: int,
                      direction: int = 0) -> int:
    for idx, event in enumerate(events):
        if event.slot == slot and (not direction or event.direction == direction):
            return idx
    # 方向不一致时退化为只按槽号（锁定对可能来自带方向的旧台账）
    for idx, event in enumerate(events):
        if event.slot == slot:
            return idx
    raise PairingInputError(f"locked slot {slot} not found in event ledger")


def repare_with_labels(
    front: Iterable[ChangeEvent | dict],
    rear: Iterable[ChangeEvent | dict],
    locked: Sequence[LockedPair | BatchPair | dict],
    rule: PairRule | None = None,
    *,
    numbering: Callable[[int], str] | None = None,
) -> PairingPlan:
    """晚到记录重配：已贴批号的两槽锁定保留，其余点重新最优配对。"""
    return recommend_pairs(front, rear, rule, numbering=numbering, locked=locked)


# --------------------------------------------------------------------------- #
# 贴签板：并发安全的批号状态
# --------------------------------------------------------------------------- #

class LabelBoard:
    """槽号贴签台账。

    所有读写都在同一把 ``RLock`` 内完成；``commit_pair`` 是原子的
    “两槽贴同一批号”操作，并在提交前校验槽位独占与批序（不交叉）。
    多个接料员线程可并发调用，最终状态与串行提交等价。
    """

    def __init__(self, rule: PairRule | None = None, prefix: str = "B", width: int = 2):
        self.rule = rule or PairRule()
        self.prefix = prefix
        self.width = width
        self._lock = threading.RLock()
        self._batches: dict[str, LabeledBatch] = {}
        self._front_owner: dict[int, str] = {}
        self._rear_owner: dict[int, str] = {}
        self._seq = 0
        self._version = 0

    # ----- 批号分配 ----- #
    def allocate_batch_no(self) -> str:
        with self._lock:
            self._seq += 1
            return f"{self.prefix}{self._seq:0{self.width}d}"

    def _seed_seq_from_existing(self) -> None:
        for no in self._batches:
            digits = "".join(ch for ch in no if ch.isdigit())
            if digits:
                self._seq = max(self._seq, int(digits))

    # ----- 贴签提交 ----- #
    def commit_pair(
        self,
        batch_no: str,
        front_slot: int,
        rear_slot: int,
        direction: int | str = 0,
        labeler: str | None = None,
    ) -> LabeledBatch:
        """原子提交一对贴签；重复提交同一槽对是幂等的。"""
        batch_no = str(batch_no)
        direction = normalize_direction(direction) if direction not in (0, "0", None) else 0
        with self._lock:
            if batch_no in self._batches:
                existing = self._batches[batch_no]
                if (existing.front_slot == front_slot and
                        existing.rear_slot == rear_slot):
                    return existing  # 幂等
                raise BatchIdConflict(
                    f"batch {batch_no} already labels slots "
                    f"{existing.front_slot}/{existing.rear_slot}"
                )

            if front_slot in self._front_owner:
                raise SlotAlreadyLabeled(
                    f"front slot {front_slot} already labeled as {self._front_owner[front_slot]}"
                )
            if rear_slot in self._rear_owner:
                raise SlotAlreadyLabeled(
                    f"rear slot {rear_slot} already labeled as {self._rear_owner[rear_slot]}"
                )

            lag = self.rule.lag(front_slot, rear_slot)
            if not (self.rule.min_lag <= lag <= self.rule.max_lag):
                raise PairRuleViolation(
                    f"batch {batch_no}: lag {lag} not in "
                    f"[{self.rule.min_lag},{self.rule.max_lag}]"
                )

            # 批序校验：插入后按前槽排序，后槽必须严格递增（不得交叉）
            candidate = (front_slot, rear_slot, batch_no)
            anchors = [(b.front_slot, b.rear_slot, b.batch_no)
                       for b in self._batches.values()]
            anchors.append(candidate)
            _order_check(anchors)

            record = LabeledBatch(batch_no, front_slot, rear_slot,
                                  direction if direction != 0 else self._infer_direction(front_slot, rear_slot),
                                  labeler, self._version + 1)
            self._batches[batch_no] = record
            self._front_owner[front_slot] = batch_no
            self._rear_owner[rear_slot] = batch_no
            self._version += 1
            return record

    def _infer_direction(self, front_slot: int, rear_slot: int) -> int:
        # 板本身不持有读数方向时，方向留 0（未知）；不影响顺序与槽位约束。
        return 0

    def commit_plan(self, plan: PairingPlan, labeler: str | None = None,
                   only_unlocked: bool = False) -> list[LabeledBatch]:
        """按推荐计划逐对贴签（接料员照槽号贴）。"""
        committed: list[LabeledBatch] = []
        for pair in plan.pairs:
            if only_unlocked and pair.locked:
                continue
            committed.append(
                self.commit_pair(
                    pair.batch_no, pair.front.slot, pair.rear.slot,
                    pair.direction, labeler=labeler,
                )
            )
        return committed

    # ----- 查询 ----- #
    def batch_of_slot(self, shed: str, slot: int) -> str | None:
        with self._lock:
            owner = self._front_owner if shed in ("front", "前棚", "f") else self._rear_owner
            return owner.get(slot)

    def get_batch(self, batch_no: str) -> LabeledBatch | None:
        with self._lock:
            return self._batches.get(str(batch_no))

    def ordered_batches(self) -> list[LabeledBatch]:
        """按前棚槽号（批序）返回已贴批号。"""
        with self._lock:
            return sorted(self._batches.values(), key=lambda b: b.front_slot)

    def locked_pairs(self) -> list[LockedPair]:
        return [LockedPair(b.batch_no, b.front_slot, b.rear_slot,
                          b.direction, b.labeler) for b in self.ordered_batches()]

    @property
    def version(self) -> int:
        with self._lock:
            return self._version

    def snapshot(self) -> dict:
        with self._lock:
            ordered = self.ordered_batches()
            return {
                "version": self._version,
                "batch_count": len(ordered),
                "rule": self.rule.to_dict(),
                "batches": [
                    {
                        "batch_no": b.batch_no,
                        "front_slot": b.front_slot,
                        "rear_slot": b.rear_slot,
                        "lag_slots": self.rule.lag(b.front_slot, b.rear_slot),
                        "deviation_slots": self.rule.deviation(
                            self.rule.lag(b.front_slot, b.rear_slot)),
                        "direction": ("up" if b.direction > 0 else
                                      "down" if b.direction < 0 else None),
                        "labeler": b.labeler,
                    }
                    for b in ordered
                ],
                "front_slot_labels": dict(sorted(self._front_owner.items())),
                "rear_slot_labels": dict(sorted(self._rear_owner.items())),
            }

    # ----- 晚到记录重配 ----- #
    def repare(self, front: Iterable[ChangeEvent | dict],
               rear: Iterable[ChangeEvent | dict]) -> PairingPlan:
        """携带全部已贴批号重配；锁定对原样保留，新对分配延续批号。"""
        with self._lock:
            locked = self.locked_pairs()
            self._seed_seq_from_existing()

            def numbering(order: int) -> str:
                # 新批编号在现有批号序列之后延续，避免与已贴标签冲突
                return self.allocate_batch_no()

            plan = recommend_pairs(
                front, rear, self.rule, numbering=numbering, locked=locked
            )
            # 重配结果里的新批号已由分配器发号；锁定对保持原号。
            return plan


# --------------------------------------------------------------------------- #
# 从获批日志提取“经留出确认的称重变点”
# --------------------------------------------------------------------------- #

def extract_weighing_events(
    rows: Sequence[dict],
    window_slots: int = 9,
    *,
    signal: str = "cart_inbound_kg",
    detection_threshold: float = 3.4,
    confirmation_threshold: float = 2.7,
) -> list[ChangeEvent]:
    """用获批的稳健双窗 CUSUM 同口径，在称重通道上提取留出确认变点。

    复用 ``src.domain.algorithm`` 的 scout/confirmation 三分行拆分、MAD 尺度
    （含尺度下限）与峰值塌陷规则；只保留发现与留出确认方向一致且确认幅度
    过阈的峰值。返回按槽号排序的 ``ChangeEvent``。

    延迟导入 numpy/algorithm，使配对核心模块在无 numpy 环境也可导入。
    """
    import numpy as np  # 局部导入：核心配对算法保持纯标准库

    from src.domain import algorithm as algo

    ordered = sorted(rows, key=lambda row: row["slot"])
    slots = [row["slot"] for row in ordered]
    if any(right != left + 1 for left, right in zip(slots, slots[1:])):
        raise PairingInputError("approved log slots must be consecutive and unique")
    width = window_slots
    if len(ordered) < 3 * width:
        raise PairingInputError("log too short for the configured change windows")

    values = algo.matrix(ordered, [signal])
    scout_mask = (np.arange(len(ordered)) % 3) != 1
    scout_steps = np.diff(values[scout_mask], axis=0)
    centered = scout_steps - np.median(scout_steps, axis=0)
    if signal in algo.SIGNALS:
        floor = np.array([algo.SCALE_FLOORS[algo.SIGNALS.index(signal)]])
    else:
        floor = np.array([2.0])
    scales = np.maximum(1.4826 * np.median(np.abs(centered), axis=0), floor)
    discovery, confirmation = algo.contrasts(values, width, scout_mask, scales)
    scores = np.linalg.norm(discovery, axis=1)

    # 允许调用方传入与默认不同的阈值时，临时套用同一塌陷逻辑
    peaks = sorted(
        (int(i) for i in np.flatnonzero(scores >= detection_threshold)),
        key=lambda i: (-scores[i], i),
    )
    accepted: list[int] = []
    for i in peaks:
        if all(abs(previous - i) >= width for previous in accepted):
            accepted.append(i)

    events: list[ChangeEvent] = []
    for i in sorted(accepted, key=lambda idx: ordered[idx]["slot"]):
        d = float(discovery[i, 0])
        c = float(confirmation[i, 0])
        confirmed = (
            abs(c) >= confirmation_threshold
            and np.sign(d) == np.sign(c)
            and d != 0
        )
        if not confirmed:
            continue
        direction = 1 if c > 0 else -1
        events.append(ChangeEvent(
            slot=int(ordered[i]["slot"]),
            direction=direction,
            source=signal,
            strength=round(abs(c), 6),
            event_id=ordered[i].get("id"),
        ))
    return events
