from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from ..database import get_db
from ..schemas import ExchangeCreate, ExchangePurchase
from ..services import exchange as exchange_svc
from ..services.exchange import ExchangeError

router = APIRouter(prefix="/exchanges", tags=["exchanges"])


@router.get("/eligibility/{ticket_code}")
def eligibility(ticket_code: str, db: Session = Depends(get_db)):
    """票资格查询：仅已付且未检入、未退款的票可进入换票办理。"""
    return exchange_svc.check_eligibility(db, ticket_code)


@router.post("")
def create(req: ExchangeCreate, db: Session = Depends(get_db)):
    """发起换票（合同已明示两种保障边界，须 accept_terms=true）。"""
    try:
        return exchange_svc.create_exchange(
            db,
            ticket_code=req.ticket_code,
            mode=req.mode,
            accept_terms=req.accept_terms,
            idempotency_key=req.idempotency_key,
            target_performance_id=req.target_performance_id,
            target_seat_id=req.target_seat_id,
        )
    except ExchangeError as e:
        raise HTTPException(409, str(e))


@router.get("")
def list_all(db: Session = Depends(get_db)):
    return exchange_svc.list_exchanges(db)


@router.get("/credits")
def credits(db: Session = Depends(get_db)):
    return exchange_svc.list_credits(db)


@router.get("/{exchange_id}")
def get_one(exchange_id: int, db: Session = Depends(get_db)):
    try:
        return exchange_svc.get_exchange(db, exchange_id)
    except ExchangeError as e:
        raise HTTPException(404, str(e))


@router.post("/{exchange_id}/confirm")
def confirm(exchange_id: int, db: Session = Depends(get_db)):
    """hold 路线：差额 <= 0 时确认，原子停旧启新（补款场景由支付成功自动完成）。"""
    try:
        return exchange_svc.confirm_exchange(db, exchange_id)
    except ExchangeError as e:
        raise HTTPException(409, str(e))


@router.post("/{exchange_id}/cancel")
def cancel(exchange_id: int, db: Session = Depends(get_db)):
    """取消换票（幂等）。hold：释放临占、旧票仍有效；credit 购买中：退回信用。"""
    try:
        return exchange_svc.cancel_exchange(db, exchange_id)
    except ExchangeError as e:
        raise HTTPException(409, str(e))


@router.post("/{exchange_id}/purchase")
def purchase(exchange_id: int, req: ExchangePurchase, db: Session = Depends(get_db)):
    """credit 路线：用可退信用购买新座（原子留座 + 受理支付）。"""
    try:
        return exchange_svc.purchase_with_credit(
            db, exchange_id, req.target_performance_id, req.target_seat_id
        )
    except ExchangeError as e:
        raise HTTPException(409, str(e))


@router.post("/{exchange_id}/revert")
def revert(exchange_id: int, db: Session = Depends(get_db)):
    """credit 路线：恢复旧票（须旧座仍空，不能从后来购买者手里取回）。"""
    try:
        return exchange_svc.revert_exchange(db, exchange_id)
    except ExchangeError as e:
        raise HTTPException(409, str(e))


@router.post("/credits/{credit_id}/refund")
def refund_credit(credit_id: int, db: Session = Depends(get_db)):
    """可退信用兑现：登记退款待办（独立跟踪）。"""
    try:
        return exchange_svc.refund_credit(db, credit_id)
    except ExchangeError as e:
        raise HTTPException(409, str(e))
