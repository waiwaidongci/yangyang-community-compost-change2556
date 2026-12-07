#!/usr/bin/env python3
"""两棚串联换料配法回读脚本。

默认运行仓库随附的确定性两棚示例台账，完整演示：
  1. 从获批口径（稳健双窗 CUSUM + 留出确认）复算 X14 称重变点（出处锚点）；
  2. 字典序最优配对（批数优先 → 最小化最远批次距 12 槽偏差）并输出回读表；
  3. 与“只追批数、先到先配”的贪心基线对比领班口径的改进；
  4. 多线程并发贴签（同批号两槽锁定、批序不交叉）；
  5. 晚到记录携带已贴批号重配 + 并发补签。

也可用 --input ledgers.json 传入真实的两份获批变点台账：
    {"front": [{"slot": 44, "direction": "up"}, ...],
     "rear":  [{"slot": 56, "direction": "up"}, ...]}
输出 pairing_readback.md / pairing_readback.json 到 --outdir。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
WORKSPACE_ROOT = BACKEND_ROOT.parent
sys.path.insert(0, str(BACKEND_ROOT))

from src.domain.pairing import (  # noqa: E402
    ChangeEvent,
    LabelBoard,
    PairRule,
    recommend_pairs,
)
from src.domain.pairing_demo import (  # noqa: E402
    CANONICAL_FRONT,
    CANONICAL_REAR,
    LATE_FRONT,
    LATE_REAR,
    canonical_plan,
    x14_approved_events,
)


def greedy_earliest(front, rear, rule: PairRule):
    """接料员式基线：按前槽顺序，给每个前点配最早的未用合法后点。"""
    used_rear: set[int] = set()
    pairs = []
    for f in sorted(front, key=lambda e: e.slot):
        candidates = sorted(
            (r for r in rear if r.slot not in used_rear and rule.feasible(f, r)),
            key=lambda r: r.slot,
        )
        if candidates:
            r = candidates[0]
            used_rear.add(r.slot)
            pairs.append((f.slot, r.slot, rule.lag(f.slot, r.slot),
                          rule.deviation(rule.lag(f.slot, r.slot))))
    worst = max((p[3] for p in pairs), default=0)
    return {"pairs": pairs, "batch_count": len(pairs), "worst_deviation": worst}


def concurrent_commit(board: LabelBoard, pairs, workers: int = 6):
    """多线程屏障后并发提交一批配对贴签，返回异常列表。"""
    errors: list[Exception] = []
    pairs = list(pairs)
    barrier = threading.Barrier(max(1, len(pairs)))

    def commit(index_pair):
        index, pair = index_pair
        try:
            barrier.wait()
            board.commit_pair(
                pair.batch_no, pair.front.slot, pair.rear.slot,
                pair.direction, labeler=f"贴签员-{index % workers + 1}",
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(commit, list(enumerate(pairs))))
    return errors


def load_ledgers(path: Path):
    data = json.loads(path.read_text(encoding="utf-8"))
    front = [ChangeEvent(slot=row["slot"], direction=row["direction"],
                         source=row.get("source", "input:front")) for row in data["front"]]
    rear = [ChangeEvent(slot=row["slot"], direction=row["direction"],
                        source=row.get("source", "input:rear")) for row in data["rear"]]
    rule_data = data.get("rule") or {}
    rule = PairRule(
        min_lag=rule_data.get("min_lag", 6),
        max_lag=rule_data.get("max_lag", 24),
        ideal_lag=rule_data.get("ideal_lag", 12),
    )
    return front, rear, rule


def build_report(args) -> tuple[str, dict]:
    rule = PairRule()
    if args.input:
        front, rear, rule = load_ledgers(Path(args.input))
        headline = recommend_pairs(front, rear, rule)
        ledger_note = f"来自输入台账 `{args.input}`（{len(front)} 个前棚点 / {len(rear)} 个后棚点）。"
        demo_state = None
    else:
        headline = canonical_plan(rule)
        front, rear = headline.front, headline.rear
        ledger_note = (
            "仓库快照仅随附单棚日志 `xiaopu-yard-shift-X14.csv`；"
            "本回读使用与工单口径一致的确定性两棚示例台账 "
            "`src/domain/pairing_demo.py`（6 前 / 14 后，含诱饵与竞争边），"
            "真实两棚获批台账可经 `--input` 或 `/api/pairing/recommend` 接入。"
        )

    baseline = greedy_earliest(front, rear, rule)

    # ---- 贴签 + 晚到重配状态演示（始终用标准台账，保证可复现） ----
    state_section = None
    if not args.input:
        board = LabelBoard(rule)
        errors = concurrent_commit(board, headline.pairs)
        initial_snapshot = board.snapshot()
        assert not errors, errors

        late_front = front + [ChangeEvent(s, d, src) for s, d, src in LATE_FRONT]
        late_rear = rear + [ChangeEvent(s, d, src) for s, d, src in LATE_REAR]
        repaired = board.repare(late_front, late_rear)
        new_pairs = [p for p in repaired.pairs if not p.locked]
        late_errors = concurrent_commit(board, new_pairs) if new_pairs else []
        final_snapshot = board.snapshot()
        state_section = {
            "initial_concurrent_label_errors": [str(e) for e in errors],
            "initial_board": initial_snapshot,
            "repaired_plan": repaired.to_dict(),
            "new_pairs_committed_concurrently": [p.to_dict() for p in new_pairs],
            "late_commit_errors": [str(e) for e in late_errors],
            "final_board": final_snapshot,
        }

    # ---- X14 真实获批日志锚点 ----
    x14_section = None
    try:
        from src.domain.fixture import sample_rows
        from src.domain import algorithm, decision
        from src.domain.contract import Parameters

        rows = sample_rows()
        result = algorithm.evaluate(rows, Parameters(window_slots=9))
        handoff = decision.handoff(result)
        events = x14_approved_events(9)
        x14_section = {
            "sample_file": "xiaopu-yard-shift-X14.csv",
            "window_slots": 9,
            "metrics": result["metrics"],
            "handoff_eligible": handoff["eligible"],
            "handoff_rule": decision.RULE,
            "weighing_confirmed_events": [e.to_dict() for e in events],
        }
    except Exception as exc:  # noqa: BLE001
        x14_section = {"error": f"{type(exc).__name__}: {exc}"}

    report = {
        "headline_plan": headline.to_dict(),
        "greedy_baseline": baseline,
        "stakeholder_tradeoff": {
            "receiver_max_count_greedy": {
                "batch_count": baseline["batch_count"],
                "worst_deviation_slots": baseline["worst_deviation"],
            },
            "foreman_lex_optimum": {
                "batch_count": headline.batch_count,
                "worst_deviation_slots": headline.worst_deviation,
                "bottleneck": headline.bottleneck,
            },
        },
        "labeling_and_late_repair": state_section,
        "x14_approved_log_anchor": x14_section,
        "provenance_note": ledger_note,
    }

    md = render_markdown(report, headline, baseline, ledger_note, state_section, x14_section,
                        canonical=not args.input)
    return md, report


def _table_rows(plan) -> list[str]:
    rows = []
    for p in plan.pairs:
        rows.append(
            f"| {p.batch_no} | {p.front.slot} | {p.rear.slot} | {p.lag} | "
            f"{p.deviation} | {'同涨↑' if p.direction > 0 else '同跌↓'} | "
            f"{'已贴锁定' if p.locked else '待贴'} |"
        )
    return rows


def render_markdown(report, plan, baseline, note, state, x14, canonical: bool = True) -> str:
    s = plan.summary()
    lines = [
        "# 两棚串联换料 · 配法推荐与回读",
        "",
        "## 一、推荐配法（字典序最优）",
        "",
        f"规则：后棚晚 **{s['rule']['min_lag']}–{s['rule']['max_lag']}** 槽；"
        f"两边同涨/同跌才配对；每点只用一次；批序按前棚槽号递增、后棚槽号严格递增。"
        f"常态滞后 **{s['rule']['ideal_lag']}** 槽。",
        "",
        f"**回读结论：配出 {s['batch_count']} 批；最远一批偏离常态 "
        f"{s['worst_deviation_slots']} 槽**（批号 "
        f"{', '.join(s['worst_batch_nos'])}，滞后 {s['worst_lags_slots']} 槽）；"
        f"总偏差 {s['total_deviation_slots']} 槽。",
        "",
        "| 批号 | 前棚槽（称重变点） | 后棚槽（称重变点） | 滞后(槽) | 距12槽差 | 方向 | 贴签状态 |",
        "|---|---:|---:|---:|---:|---|---|",
        *_table_rows(plan),
        "",
    ]
    if s["front_unmatched_slots"] or s["rear_unmatched_slots"]:
        lines.append(
            f"未用上的点：前棚 {s['front_unmatched_slots'] or '无'}；"
            f"后棚 {s['rear_unmatched_slots'] or '无'}（诱饵/竞争点，不强行配对）。"
        )
        lines.append("")

    trade = report["stakeholder_tradeoff"]
    if canonical:
        greedy_desc = "按前槽顺序取最早可用后点，B02–B05 都选了滞后 6 槽的边"
        optimum_desc = "同是 6 批，把可替代的配对改到滞后 12 槽，仅 B01 受 F20 窗口所限为滞后 8"
    else:
        greedy_desc = "按前槽顺序取最早可用后点，只保证批数"
        optimum_desc = "最大批数下再最小化最远偏差与总偏差"
    lines += [
        "## 二、两个岗位目标的取舍",
        "",
        "| 口径 | 认出批数 | 最远差12槽 | 说明 |",
        "|---|---:|---:|---|",
        f"| 接料员式：只追批数、先到先配（贪心基线） | "
        f"{trade['receiver_max_count_greedy']['batch_count']} | "
        f"{trade['receiver_max_count_greedy']['worst_deviation_slots']} | "
        f"{greedy_desc} |",
        f"| 领班式：最大批数下最小化最远偏差（本推荐） | "
        f"{trade['foreman_lex_optimum']['batch_count']} | "
        f"{trade['foreman_lex_optimum']['worst_deviation_slots']} | "
        f"{optimum_desc} |",
        "",
        f"贪心基线明细：{baseline['pairs']}",
        "",
        "## 三、贴签、晚到重配与并发",
        "",
        "接料员照表中槽号贴签；同一批号的前/后两槽在贴签板上原子提交并锁定，"
        "重复提交幂等，槽位复用、批号冲突、交叉批序都会被拒绝（409/422）。",
        "",
    ]
    if state:
        fb = state["final_board"]
        lines += [
            f"- 首轮 {len(plan.pairs)} 对由 6 个贴签线程在屏障后并发提交，"
            f"错误数 {len(state['initial_concurrent_label_errors'])}；板版本 "
            f"{state['initial_board']['version']}。",
            f"- 晚到记录槽位 {[s[0] for s in LATE_FRONT]} / {[s[0] for s in LATE_REAR]} 并入后重配："
            f"原 6 个批号与槽对原样保留（locked），新增 "
            f"{len(state['new_pairs_committed_concurrently'])} 对："
            + ", ".join(
                f"{p['batch_no']}({p['front_slot']}→{p['rear_slot']})"
                for p in state["new_pairs_committed_concurrently"]
            )
            + f"；补签并发错误 {len(state['late_commit_errors'])}。",
            f"- 最终贴签板 {fb['batch_count']} 批，按前槽排序后后槽严格递增：",
            "",
            "| 批号 | 前槽 | 后槽 | 滞后 | 距12差 | 贴签员 |",
            "|---|---:|---:|---:|---:|---|",
        ]
        for b in fb["batches"]:
            lines.append(
                f"| {b['batch_no']} | {b['front_slot']} | {b['rear_slot']} | "
                f"{b['lag_slots']} | {b['deviation_slots']} | {b.get('labeler') or ''} |"
            )
        lines.append("")
    else:
        lines.append("- `--input` 模式只输出推荐与基线；贴签板可经 `/api/pairing/boards` 体验。")
        lines.append("")

    lines += [
        "## 四、数据出处：获批日志的留出确认称重变点",
        "",
        f"> {note}",
        "",
    ]
    if x14 and "metrics" in x14:
        m = x14["metrics"]
        lines += [
            f"对仓库种子日志 `{x14['sample_file']}` 以默认 window_slots="
            f"{x14['window_slots']} 跑稳健双窗 CUSUM：候选 {m['candidate_boundary_count']}、"
            f"留出确认 {m['confirmed_boundary_count']}、"
            f"`holdout_confirmed_share={m['holdout_confirmed_share']}`"
            f"（审核门槛 ≥ {x14['handoff_rule']['threshold']}，"
            f"handoff eligible={x14['handoff_eligible']}）。",
            "",
            "称重通道（cart_inbound_kg）同口径留出确认变点：",
            "",
            "| 槽号 | 方向 | 确认强度 | 来源记录 |",
            "|---:|---|---:|---|",
        ]
        for e in x14["weighing_confirmed_events"]:
            lines.append(
                f"| {e['slot']} | {'涨↑' if e['direction'] == 'up' else '跌↓'} | "
                f"{e['strength']} | {e['event_id'] or e['source']} |"
            )
        lines.append("")
        if canonical:
            lines += [
                "说明：X14 是单棚日志（3 个大间隔水平变化），其变点用于验证提取链路；"
                "上表两棚配法的槽号来自随附确定性双棚台账，接入真实两份获批发布清单时"
                "直接替换输入即可，求解与贴签语义不变。",
            ]
        else:
            lines += [
                "说明：上方推荐直接来自 `--input` 传入的两份获批变点台账；"
                "X14 提取结果仅用于核对同一套留出确认口径。",
            ]
    elif x14:
        lines.append(f"X14 锚点复算失败：{x14.get('error')}")
    lines += [
        "",
        "## 五、算法与接口",
        "",
        "- 求解：`src/domain/pairing.py::recommend_pairs`，保序网格 DP + "
        "最大批数 + 瓶颈二分 + 最小总偏差；随机小实例与暴力枚举 60 组对拍一致"
        "（`backend/tests/test_pairing.py`，另有 API 与并发贴签测试）。",
        "- 贴签：`LabelBoard` 线程安全提交，锁定对在 `repare` 中作为强制锚点。",
        "- API：`POST /api/pairing/recommend`、`POST /api/pairing/boards`、"
        "`POST /api/pairing/boards/{id}/commit|label-plan|repare`、"
        "`GET /api/pairing/boards/{id}/readback`、`GET /api/pairing/demo`。",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", help="真实两棚变点台账 JSON 路径")
    parser.add_argument("--outdir", default=str(WORKSPACE_ROOT / "reports"))
    args = parser.parse_args()

    md, report = build_report(args)
    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / "pairing_readback.md").write_text(md, encoding="utf-8")
    (outdir / "pairing_readback.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    print(md)
    print(f"\n[written] {outdir / 'pairing_readback.md'}")
    print(f"[written] {outdir / 'pairing_readback.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
