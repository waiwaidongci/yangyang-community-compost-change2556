"""Input contract for 社区堆肥站交班记录变点定位."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-community-compost-change'
TITLE = '社区堆肥站交班记录变点定位'
METHOD = '稳健双窗 CUSUM 变点检测'
TEAM = '小蒲社区园艺站四人值班组，负责公共堆放棚交接'
WORKFLOW = '值班组分时记录棚内空气温湿度和进场周转箱重量。按日均值核对时会漏掉半日换班偏移，多通道同时位移时难定位起始记录，翻日志时常重复查看已经核对过的时段。'
DOWNSTREAM = '向园艺站领班发布记录分段和疑似换班断点，按可用查册次数生成带前后窗口范围的复核单。'
RESOURCE = 'compost-station-shift-log'
SAMPLE_FILE = 'xiaopu-yard-shift-X14.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    slot: int = Field(ge=1, le=99999)
    shed_air_c: float = Field(ge=-20, le=60)
    shed_rh_pct: float = Field(ge=0, le=100)
    cart_inbound_kg: float = Field(ge=0, le=300)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    window_slots: int = Field(9, ge=6, le=12)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    rows.sort(key=lambda row: row["slot"])
    if any(right["slot"] != left["slot"] + 1 for left, right in zip(rows, rows[1:])):
        raise ValueError("Slots must be consecutive and unique.")
    return rows
