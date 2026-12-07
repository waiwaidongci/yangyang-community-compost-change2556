"""Handoff criterion for 社区堆肥站交班记录变点定位."""


RULE = {"metric": 'holdout_confirmed_share', "operator": '>=', "threshold": 0.67,
        "success_action": 'release_yard_shift_log_checks', "fallback_action": 'check_station_logger_alignment'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value >= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
