"""Schedule source-log checks, avoiding repeated review of the same interval."""
from collections import Counter


def plan(records, capacity):
    candidates = sorted(
        (row for row in records if row["confirmed"]),
        key=lambda row: (-row["confirmation_strength"], -row["change_score"], row["slot"]),
    )
    intervals = []
    deferred_overlap = 0
    for row in candidates:
        left, right = row["window_start_slot"], row["window_end_slot"]
        if any(earlier_left <= right and left <= earlier_right for earlier_left, earlier_right, _ in intervals):
            deferred_overlap += 1
        else:
            intervals.append((left, right, row))

    items = [
        {
            "id": row["id"], "boundary_slot": row["boundary_slot"], "window_start_slot": left,
            "window_end_slot": right, "reading_to_compare": row["dominant_reading"],
            "confirmation_strength": row["confirmation_strength"],
        }
        for left, right, row in sorted(intervals[:capacity], key=lambda values: values[0])
    ]
    return {
        "items": items,
        "capacity_unit": "shift_log_window_pairs",
        "eligible_windows": len(intervals),
        "deferred_by_capacity": len(intervals) - len(items),
        "merged_overlapping_candidates": deferred_overlap,
        "unconfirmed_candidates": sum(row["review"] and not row["confirmed"] for row in records),
        "checks_by_reading": dict(sorted(Counter(row["reading_to_compare"] for row in items).items())),
    }
