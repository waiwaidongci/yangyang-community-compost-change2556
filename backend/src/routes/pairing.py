"""Two-shed pairing and label-board API.

* ``POST /api/pairing/recommend``：纯计算推荐配法（回读槽号/批数/最远差）。
* ``POST /api/pairing/boards``：开一个贴签板会话。
* ``POST /api/pairing/boards/{id}/label-plan``：按推荐计划一次性照槽贴签。
* ``POST /api/pairing/boards/{id}/commit``：并发贴签提交一对同批号槽。
* ``POST /api/pairing/boards/{id}/repare``：晚到记录带着已贴批号重配。
* ``GET  /api/pairing/boards/{id}/readback``：板状态与最近配法回读。
"""
from uuid import UUID

from fastapi import APIRouter, Depends

from src.domain.pairing import (
    OrderViolation,
    BatchIdConflict,
    PairingError,
    PairRuleViolation,
    SlotAlreadyLabeled,
    recommend_pairs,
)
from src.errors import Problem
from src.security import current_user
from src.schemas.pairing import (
    CommitLabelIn,
    PairingRequest,
    RepareRequest,
    RuleIn,
)
from src.services import pairing as service

router = APIRouter(prefix="/pairing", tags=["Two-shed batch pairing"])


def _pairing_error(exc: PairingError) -> Problem:
    if isinstance(exc, (OrderViolation, SlotAlreadyLabeled, BatchIdConflict)):
        return Problem(409, "label_order_conflict", str(exc))
    if isinstance(exc, PairRuleViolation):
        return Problem(422, "pair_rule_violation", str(exc))
    return Problem(422, "pairing_input_invalid", str(exc))


@router.post("/recommend")
def recommend(data: PairingRequest, _user=Depends(current_user)):
    try:
        plan = recommend_pairs(
            service.build_events(data.front),
            service.build_events(data.rear),
            service.build_rule(data.rule),
        )
    except PairingError as exc:
        raise _pairing_error(exc) from exc
    return plan.to_dict()


@router.get("/demo")
def demo_readback(_user=Depends(current_user)):
    """仓库随附的确定性两棚示例台账回读（与脚本/测试同一数据源）。"""
    from src.domain.pairing_demo import canonical_plan

    return canonical_plan().to_dict()


@router.post("/boards", status_code=201)
def create_board(rule: RuleIn | None = None, _user=Depends(current_user)):
    board_id, board = service.registry.create(service.build_rule(rule))
    return {"board_id": str(board_id), **board.snapshot()}


@router.get("/boards/{board_id}")
def board_snapshot(board_id: UUID, _user=Depends(current_user)):
    board = service.registry.get(board_id)
    if board is None:
        raise Problem(404, "pairing_board_missing", "Labeling board was not found.")
    return {"board_id": str(board_id), **board.snapshot()}


@router.post("/boards/{board_id}/commit")
def commit_label(board_id: UUID, data: CommitLabelIn, _user=Depends(current_user)):
    board = service.registry.get(board_id)
    if board is None:
        raise Problem(404, "pairing_board_missing", "Labeling board was not found.")
    try:
        record = board.commit_pair(
            data.batch_no, data.front_slot, data.rear_slot,
            direction=data.direction, labeler=data.labeler,
        )
    except PairingError as exc:
        raise _pairing_error(exc) from exc
    return {"committed": record.__dict__, "board": board.snapshot()}


@router.post("/boards/{board_id}/label-plan")
def label_plan(board_id: UUID, data: PairingRequest, _user=Depends(current_user)):
    board = service.registry.get(board_id)
    if board is None:
        raise Problem(404, "pairing_board_missing", "Labeling board was not found.")
    try:
        plan = recommend_pairs(
            service.build_events(data.front),
            service.build_events(data.rear),
            service.build_rule(data.rule),
        )
        board.commit_plan(plan, labeler="api-label-plan")
    except PairingError as exc:
        raise _pairing_error(exc) from exc
    service.registry.remember(board_id, plan)
    return {"plan": plan.to_dict(), "board": board.snapshot()}


@router.post("/boards/{board_id}/repare")
def repare_board(board_id: UUID, data: RepareRequest, _user=Depends(current_user)):
    board = service.registry.get(board_id)
    if board is None:
        raise Problem(404, "pairing_board_missing", "Labeling board was not found.")
    try:
        plan = board.repare(
            service.build_events(data.front),
            service.build_events(data.rear),
        )
    except PairingError as exc:
        raise _pairing_error(exc) from exc
    service.registry.remember(board_id, plan)
    return {"plan": plan.to_dict(), "board": board.snapshot()}


@router.get("/boards/{board_id}/readback")
def board_readback(board_id: UUID, _user=Depends(current_user)):
    board = service.registry.get(board_id)
    if board is None:
        raise Problem(404, "pairing_board_missing", "Labeling board was not found.")
    plan = service.registry.last_plan(board_id)
    return {
        "board_id": str(board_id),
        "board": board.snapshot(),
        "plan": plan.to_dict() if plan is not None else None,
        "markdown": plan.to_markdown() if plan is not None else None,
    }
