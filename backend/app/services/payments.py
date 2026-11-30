"""支付模拟器（不接真实票款）。

要点：
- 接受请求即返回可查询的受理凭据 payment_no；进入支付中(paying)后，座位不再因留座时钟到期被转卖。
- 通知丢失：凭 idempotency_key 或 payment_no 查询原请求，重复提交不重复扣款/占座。
- 只有明确失败或确认撤销才释放座位。
- 成功与取消交错：以支付端最终事实为准，晚到的成功不回写成从未售出，而是生成退款待办。
"""
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..models import Order, OrderSeat, PaymentReceipt, RefundTask, Ticket


class PaymentError(Exception):
    pass


def _gen(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:16].upper()


def _receipt_dict(r: PaymentReceipt) -> dict:
    return {
        "id": r.id,
        "payment_no": r.payment_no,
        "order_id": r.order_id,
        "amount_cents": r.amount_cents,
        "status": r.status,
        "idempotency_key": r.idempotency_key,
        "note": r.note,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "processed_at": r.processed_at.isoformat() if r.processed_at else None,
    }


def submit(db: Session, order_id: int, idempotency_key: str | None = None) -> dict:
    """受理支付请求。重复键直接返回原凭据（通知丢失场景）。"""
    order = db.get(Order, order_id)
    if order is None:
        raise PaymentError("订单不存在")

    if idempotency_key:
        existing = db.scalars(
            select(PaymentReceipt).where(
                PaymentReceipt.idempotency_key == idempotency_key
            )
        ).first()
        if existing is not None:
            return _receipt_dict(existing)  # 查询原请求，幂等返回

    if order.status == "paid":
        # 已有成功支付，返回该凭据而非新建
        prev = db.scalars(
            select(PaymentReceipt).where(
                PaymentReceipt.order_id == order_id,
                PaymentReceipt.status == "succeeded",
            )
        ).first()
        if prev:
            return _receipt_dict(prev)
        raise PaymentError("订单已支付但缺少成功凭据")
    if order.status in ("canceled", "expired", "refunded", "failed"):
        raise PaymentError(f"订单当前状态 {order.status}，不能发起支付")

    receipt = PaymentReceipt(
        payment_no=_gen("PAY"),
        order_id=order.id,
        amount_cents=order.amount_cents,
        status="accepted",
        idempotency_key=idempotency_key,
    )
    db.add(receipt)
    # 进入支付中：留座时钟到期也不释放
    order.status = "paying"
    db.commit()
    db.refresh(receipt)
    return _receipt_dict(receipt)


def mark_processing(db: Session, payment_no: str) -> dict:
    r = _get_receipt(db, payment_no)
    if r.status == "accepted":
        r.status = "processing"
        db.commit()
        db.refresh(r)
    return _receipt_dict(r)


def _get_receipt(db: Session, payment_no: str) -> PaymentReceipt:
    r = db.scalars(
        select(PaymentReceipt).where(PaymentReceipt.payment_no == payment_no)
    ).first()
    if r is None:
        raise PaymentError("支付凭据不存在")
    return r


def issue_tickets(db: Session, order: Order) -> None:
    """按订单活跃座位逐座发票（每票独立码）。已发的座位不重复发。"""
    existing = {t.seat_id for t in order.tickets}
    for item in order.items:
        if item.seat_id in existing:
            continue
        # 通过关系集合追加，保证同会话内 order.tickets 立即可见
        order.tickets.append(
            Ticket(
                ticket_code=_gen("TKT"),
                order_id=order.id,
                performance_id=order.performance_id,
                seat_id=item.seat_id,
                revoked=False,
            )
        )


def succeed(db: Session, payment_no: str, note: str | None = None) -> dict:
    """支付端确认成功（可能晚到）。"""
    r = _get_receipt(db, payment_no)
    order = db.get(Order, r.order_id)
    now = clock_svc.now(db)

    if r.status == "succeeded":
        return _receipt_dict(r)  # 幂等

    if order.status == "paid":
        r.status = "succeeded"
        r.processed_at = now
        r.note = note or r.note
        db.commit()
        db.refresh(r)
        return _receipt_dict(r)

    if order.status in ("canceled", "expired", "failed"):
        # 晚到的成功：座位可能已释放/转售。不回写成从未售出，
        # 记支付成功事实并生成退款待办，不重新占座、不发票。
        r.status = "succeeded"
        r.processed_at = now
        r.note = note or "成功通知晚到，座位此前已释放"
        order.status = "refunded"
        db.add(
            RefundTask(
                order_id=order.id,
                payment_id=r.id,
                amount_cents=r.amount_cents,
                status="pending",
                reason="支付成功晚于释放/撤销，款项需退还，座位不回收",
            )
        )
        db.commit()
        db.refresh(r)
        return _receipt_dict(r)

    # 正常成功：created/paying -> paid，按座位发票
    r.status = "succeeded"
    r.processed_at = now
    r.note = note
    order.status = "paid"
    order.paid_at = now
    issue_tickets(db, order)
    # 换票联动：该订单若是换票新订单，补款成功即原子停旧启新
    from . import exchange as exchange_svc

    exchange_svc.on_payment_succeeded(db, order)
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def fail(db: Session, payment_no: str, note: str | None = None) -> dict:
    """明确失败：释放座位。"""
    r = _get_receipt(db, payment_no)
    order = db.get(Order, r.order_id)
    if r.status in ("failed", "canceled"):
        return _receipt_dict(r)
    if order.status == "paid" or r.status == "succeeded":
        raise PaymentError("支付已成功，不能改为失败")
    r.status = "failed"
    r.processed_at = clock_svc.now(db)
    r.note = note
    if order.status in ("created", "paying"):
        order.status = "failed"
        for item in order.items:
            item.active = False
        # 换票联动：补款失败 -> 释放新座，按路线终止或退回信用
        from . import exchange as exchange_svc

        exchange_svc.on_new_order_released(db, order, "补款支付失败")
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def cancel(db: Session, payment_no: str, note: str | None = None) -> dict:
    """确认撤销。未支付则释放座位；已支付则走退款（停用票、释放座位、退款待办）。"""
    r = _get_receipt(db, payment_no)
    order = db.get(Order, r.order_id)
    now = clock_svc.now(db)

    if order.status == "paid":
        from . import exchange as exchange_svc

        # 旧票所在订单：票款价值已随换票转移（进行中/已换出/信用已退）时禁止直接撤销，
        # 防止同一笔票款被退两次（无票有款漏洞）。
        exchange_svc.guard_order_refund(db, order)
        # 已支付后的撤销 = 退款：票停用，座位释放，登记退款待办
        r.status = "canceled"
        r.processed_at = now
        r.note = note or "支付后撤销，办理退款"
        order.status = "refunded"
        order.canceled_at = now
        for t in order.tickets:
            t.revoked = True
        for item in order.items:
            item.active = False
        db.add(
            RefundTask(
                order_id=order.id,
                payment_id=r.id,
                amount_cents=r.amount_cents,
                status="pending",
                reason="确认撤销已支付订单，退款并停用票、释放座位",
            )
        )
        # 换票联动：已完成换票的新订单被撤销 -> 补款照退，旧票价值等额转为可退信用，
        # 保证观众「不无票无款」。
        exchange_svc.compensate_completed_exchange(db, order)
        db.commit()
        db.refresh(r)
        return _receipt_dict(r)

    r.status = "canceled"
    r.processed_at = now
    r.note = note
    if order.status in ("created", "paying"):
        order.status = "canceled"
        order.canceled_at = now
        for item in order.items:
            item.active = False
        # 换票联动：补款撤销 -> 释放新座，按路线终止或退回信用
        from . import exchange as exchange_svc

        exchange_svc.on_new_order_released(db, order, "补款撤销")
    db.commit()
    db.refresh(r)
    return _receipt_dict(r)


def get_receipt(db: Session, payment_no: str) -> dict:
    return _receipt_dict(_get_receipt(db, payment_no))


def find_by_idempotency(db: Session, key: str) -> dict | None:
    r = db.scalars(
        select(PaymentReceipt).where(PaymentReceipt.idempotency_key == key)
    ).first()
    return _receipt_dict(r) if r else None


def list_receipts(db: Session, order_id: int | None = None) -> list[dict]:
    stmt = select(PaymentReceipt).order_by(PaymentReceipt.id.desc())
    if order_id is not None:
        stmt = stmt.where(PaymentReceipt.order_id == order_id)
    return [_receipt_dict(r) for r in db.scalars(stmt).all()]


def _refund_dict(task: RefundTask) -> dict:
    return {
        "id": task.id,
        "order_id": task.order_id,
        "payment_id": task.payment_id,
        "amount_cents": task.amount_cents,
        "status": task.status,
        "reason": task.reason,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "done_at": task.done_at.isoformat() if task.done_at else None,
    }


def process_refund(db: Session, refund_id: int, simulate_fail: bool = False) -> dict:
    """办理退款待办。failed（渠道失败）可重试；已 done 重复办理幂等返回。

    退款失败只标记状态、不抹掉待办，资金始终可追。
    """
    task = db.get(RefundTask, refund_id)
    if task is None:
        raise PaymentError("退款待办不存在")
    if task.status == "done":
        return _refund_dict(task)  # 重复办理幂等
    if simulate_fail:
        task.status = "failed"
        db.commit()
        db.refresh(task)
        return _refund_dict(task)
    task.status = "done"
    task.done_at = clock_svc.now(db)
    db.commit()
    db.refresh(task)
    return _refund_dict(task)


def list_refunds(db: Session) -> list[dict]:
    return [
        _refund_dict(t)
        for t in db.scalars(select(RefundTask).order_by(RefundTask.id.desc())).all()
    ]
