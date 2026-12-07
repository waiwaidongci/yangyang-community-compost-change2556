"""Request schemas for the two-shed batch pairing workflow."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class EventIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    slot: int = Field(ge=1, le=99999)
    direction: int | str = Field(description="+1/-1 或 up/down、涨/跌")
    source: str = Field(default="", max_length=120)
    strength: float | None = Field(default=None, ge=0)
    event_id: str | None = Field(default=None, max_length=96)


class RuleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_lag: int = Field(default=6, ge=0, le=999)
    max_lag: int = Field(default=24, ge=1, le=999)
    ideal_lag: int = Field(default=12, ge=0, le=999)


class PairingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    front: list[EventIn] = Field(min_length=1)
    rear: list[EventIn] = Field(min_length=1)
    rule: RuleIn | None = None


class CommitLabelIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    batch_no: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    front_slot: int = Field(ge=1, le=99999)
    rear_slot: int = Field(ge=1, le=99999)
    direction: int | str = Field(default=0)
    labeler: str | None = Field(default=None, max_length=80)


class RepareRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    front: list[EventIn] = Field(min_length=1)
    rear: list[EventIn] = Field(min_length=1)
    rule: RuleIn | None = None
