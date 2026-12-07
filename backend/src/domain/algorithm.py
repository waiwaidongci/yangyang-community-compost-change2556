"""Locate coherent step changes with independent discovery and confirmation rows."""
import numpy as np

from src.domain.numeric import matrix, number


SIGNALS = ("shed_air_c", "shed_rh_pct", "cart_inbound_kg")
SCALE_FLOORS = np.array((0.35, 1.5, 2.0))
DETECTION_THRESHOLD = 3.4
CONFIRM_THRESHOLD = 2.7


def contrasts(values, width, scout_mask, scales):
    """Compute median-based cumulative level contrasts at possible boundaries."""
    discovery = np.zeros_like(values)
    confirmation = np.zeros_like(values)
    for i in range(width, len(values) - width + 1):
        previous = slice(i - width, i)
        following = slice(i, i + width)
        left, right = values[previous], values[following]
        scout_left, scout_right = scout_mask[previous], scout_mask[following]
        discovery[i] = np.median(right[scout_right], axis=0) - np.median(left[scout_left], axis=0)
        confirmation[i] = np.median(right[~scout_right], axis=0) - np.median(left[~scout_left], axis=0)
    return discovery / scales, confirmation / scales


def peak_indices(scores, width):
    """Collapse nearby maxima by preferring the higher contrast first."""
    peaks = sorted(
        (int(i) for i in np.flatnonzero(scores >= DETECTION_THRESHOLD)),
        key=lambda i: (-scores[i], i),
    )
    accepted = []
    for i in peaks:
        if all(abs(previous - i) >= width for previous in accepted):
            accepted.append(i)
    return accepted


def shift_fields(rows, discovery, confirmation, index, radius):
    primary = int(np.argmax(np.abs(discovery[index])))
    confirmed = (
        np.linalg.norm(confirmation[index]) >= CONFIRM_THRESHOLD
        and abs(confirmation[index, primary]) >= 1.0
        and np.sign(discovery[index, primary]) == np.sign(confirmation[index, primary])
    )
    return {
        "boundary_slot": rows[index]["slot"],
        "window_start_slot": rows[index - radius]["slot"],
        "window_end_slot": rows[index + radius - 1]["slot"],
        "dominant_reading": SIGNALS[primary],
        "confirmed": bool(confirmed),
        "confirmation_strength": number(np.linalg.norm(confirmation[index])),
    }


def evaluate(rows, params):
    rows = sorted(rows, key=lambda row: row["slot"])
    slots = [row["slot"] for row in rows]
    if any(right != left + 1 for left, right in zip(slots, slots[1:])):
        raise ValueError("Shift slots must be integer readings at a fixed interval without gaps or duplicates.")
    width = params.window_slots
    if len(rows) < 3 * width:
        raise ValueError("Collect at least three change windows of regularly spaced observations.")
    values = matrix(rows, SIGNALS)
    scout_mask = (np.arange(len(rows)) % 3) != 1
    scout_steps = np.diff(values[scout_mask], axis=0)
    centered = scout_steps - np.median(scout_steps, axis=0)
    scales = np.maximum(1.4826 * np.median(np.abs(centered), axis=0), SCALE_FLOORS)
    discovery, confirmation = contrasts(values, width, scout_mask, scales)
    scores = np.linalg.norm(discovery, axis=1)

    shifts = {
        index: shift_fields(rows, discovery, confirmation, index, width)
        for index in peak_indices(scores, width)
    }
    confirmed_count = sum(event["confirmed"] for event in shifts.values())
    empty_fields = dict.fromkeys((
        "boundary_slot", "window_start_slot", "window_end_slot", "dominant_reading", "confirmation_strength"
    ))
    empty_fields["confirmed"] = False
    return {
        "metrics": {
            "holdout_confirmed_share": number(confirmed_count / len(shifts)) if shifts else 1.0,
            "candidate_boundary_count": len(shifts),
            "confirmed_boundary_count": confirmed_count,
        },
        "diagnostics": {
            "discovery_rows": int(scout_mask.sum()), "confirmation_rows": int((~scout_mask).sum()),
            "window_slots": width, "candidate_threshold": DETECTION_THRESHOLD, "confirmation_threshold": CONFIRM_THRESHOLD,
            "reading_scales": dict(zip(SIGNALS, map(number, scales))),
            "scoreable_slots": len(rows) - 2 * width + 1,
            "confirmed_boundaries": [shift for _, shift in sorted(shifts.items()) if shift["confirmed"]],
        },
        "records": [
            {
                "id": row["id"], "slot": row["slot"], "change_score": number(scores[i]),
                "review": i in shifts, **shifts.get(i, empty_fields),
            }
            for i, row in enumerate(rows)
        ],
    }
