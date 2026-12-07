"""Generate regularly spaced shed readings around synthetic schedule changes."""
import numpy as np


SCHEDULE = (
    (0, (16.0, 47.0, 31.0)),
    (43, (17.5, 58.0, 47.5)),
    (89, (20.5, 56.5, 62.0)),
    (132, (18.0, 49.0, 33.0)),
)


def sample_rows():
    rng = np.random.default_rng(86421)
    rows = []
    for i in range(180):
        center = next(values for start, values in reversed(SCHEDULE) if i >= start)
        temp, humidity, inbound = rng.normal(center, (0.25, 0.75, 0.85))
        rows.append({
            "id": f"xp-log-{i + 1:03d}", "slot": i + 1,
            "shed_air_c": round(float(temp), 3),
            "shed_rh_pct": round(float(humidity), 3),
            "cart_inbound_kg": round(float(inbound), 3),
        })
    return rows
