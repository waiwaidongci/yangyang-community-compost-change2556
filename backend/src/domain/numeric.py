"""Numerical conversion with explicit handling of underspecified input."""
import math

import numpy as np


def number(value):
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("The selected observations produced a non-finite statistic.")
    return round(value, 6)


def matrix(rows, fields):
    return np.asarray([[row[field] for field in fields] for row in rows], dtype=float)


def binary_labels(rows, field):
    target = matrix(rows, [field]).ravel().astype(int)
    if np.min(np.bincount(target, minlength=2)) < 5:
        raise ValueError(f"{field} must include at least five observations for each label.")
    return target


def sample_records(rows, scores, flags, metric):
    return [
        {"id": row["id"], metric: number(score), "review": bool(flag)}
        for row, score, flag in zip(rows, scores, flags)
    ]
