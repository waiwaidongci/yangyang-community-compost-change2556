from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import Role, RunState
from src.errors import Problem
from src.security import current_user, require
from src.schemas.runs import RunDetail, RunInput, RunItem
from src.services import runs


router = APIRouter(prefix="/runs", tags=["Model runs"])


@router.post("", response_model=RunItem, status_code=202)
def submit(
    data: RunInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"submit:{user['id']}", 20):
        raise Problem(429, "run_limited", "Run quota reached.")
    return runs.submit(data, user["id"], key)


@router.get("", response_model=list[RunItem])
def list_runs(
    state: RunState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return runs.list_runs(state, limit, offset)


@router.get("/{run_id}", response_model=RunDetail)
def detail(run_id: UUID, _user=Depends(current_user)):
    return runs.detail(run_id)
