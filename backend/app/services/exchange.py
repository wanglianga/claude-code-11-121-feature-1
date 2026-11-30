"""换票办理服务。

观众临时要换到另一场，售票员把旧票、目标座位和差额一起办清（不是只改订单上的场次）。
合同明示本次换票可采用两种保障边界，观众在发起时已接受：

- hold   保留原票等待：先临占新座并保留旧票，差额收退确认后原子停旧启新。
         代价：新旧两处席位在确认前都不能卖。期间旧票仍有效（可检入，
         一旦检入，尚未生效的换票整体停止并释放其临占）。
- credit 先转可退信用：旧票停用、释放旧座、记等额可退信用，再购买新座。
         少占席位，但目标可能被抢——失去目标不丢信用，可重新选位。

资金守恒：
- 低价换高价只收差额（补款凭据金额 = 新价 - 旧价）；
- 高价换低价的差额退款登记独立退款待办跟踪，不阻塞换票生效；
- 已实际收款不随取消抹掉：换票终止/晚到成功时，已收补款一律登记退款待办；
- 新旧票有明确替换关系（exchange 记录 old/new 票与订单），同一办理重试不多发新票。
"""
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import clock as clock_svc
from ..config import HOLD_MINUTES
from ..models import (
    Credit,
    Exchange,
    Order,
    OrderSeat,
    Performance,
    RefundTask,
    Ticket,
    VenueSeat,
)
from .payments import issue_tickets
from .seats import seat_map, sweep_expired_holds

# 进行中的办理状态（一张旧票同时只允许一个）
ACTIVE_STATUSES = ("awaiting_payment", "credit_issued", "purchasing")
TERMINAL_STATUSES = ("completed", "canceled", "reverted", "closed_refunded")

# 合同保障边界文案（发起时向观众明示，前后端共用）
TERMS = {
    "hold": "保留原票等待：先临占新座并保留旧票，差额收退确认后原子停旧启新；"
    "确认前新旧两处席位都不能卖，期间旧票仍有效可检入（一旦检入，本次换票整体停止并释放临占）。",
    "credit": "先转可退信用：旧票立即停用、释放旧座并记等额可退信用，再购买新座；"
    "少占席位，但目标可能被抢——失去目标不丢信用，可重新选位或申请退现金。",
}


class ExchangeError(Exception):
    pass


def _gen(prefix: str) -> str:
    return prefix + uuid.uuid4().hex[:12].upper()


# ---------------------------------------------------------------- 查询与呈现


def _get(db: Session, exchange_id: int) -> Exchange:
    ex = db.get(Exchange, exchange_id)
    if ex is None:
        raise ExchangeError("换票办理单不存在")
    return ex


def _seat_label(db: Session, seat_id: int | None) -> str | None:
    if seat_id is None:
        return None
    s = db.get(VenueSeat, seat_id)
    return f"{s.row_label}排{s.col_no}座" if s else None


def _active_exchange_of_ticket(db: Session, ticket_id: int) -> Exchange | None:
    return db.scalars(
        select(Exchange).where(
            Exchange.old_ticket_id == ticket_id,
            Exchange.status.in_(ACTIVE_STATUSES),
        )
    ).first()


def check_eligibility(db: Session, ticket_code: str) -> dict:
    """票资格查询：仅已付且未检入、未退款的票可进入换票办理。"""
    ticket = db.scalars(
        select(Ticket).where(Ticket.ticket_code == ticket_code)
    ).first()
    if ticket is None:
        return {"eligible": False, "reason": "票码不存在", "ticket_code": ticket_code}
    order = db.get(Order, ticket.order_id)
    perf = db.get(Performance, ticket.performance_id)
    base = {
        "ticket_code": ticket.ticket_code,
        "ticket_id": ticket.id,
        "order_id": order.id if order else None,
        "order_no": order.order_no if order else None,
        "order_status": order.status if order else None,
        "customer_name": order.customer_name if order else None,
        "performance_id": ticket.performance_id,
        "performance_title": perf.title if perf else None,
        "seat": _seat_label(db, ticket.seat_id),
        "seat_id": ticket.seat_id,
        "unit_price_cents": _ticket_unit_price(ticket),
        "revoked": ticket.revoked,
        "checked_in": bool(ticket.checkins),
        "terms": TERMS,
    }
    active = _active_exchange_of_ticket(db, ticket.id)
    if order is None or order.status != "paid":
        return {**base, "eligible": False, "reason": "仅已支付的票可换票（未支付或已退款不可办理）"}
    if ticket.revoked:
        return {**base, "eligible": False, "reason": "该票已停用（退款或已换出），不可办理"}
    if ticket.checkins:
        return {**base, "eligible": False, "reason": "该票已检入，不可办理换票"}
    if active is not None:
        return {
            **base,
            "eligible": False,
            "reason": f"该票已有进行中的换票办理（{active.exchange_no}）",
            "active_exchange_id": active.id,
        }
    return {**base, "eligible": True, "reason": "已付、未检入、未退款，可办理换票"}


def _ticket_unit_price(ticket: Ticket) -> int:
    for item in ticket.order.items:
        if item.seat_id == ticket.seat_id:
            return item.unit_price_cents
    return 0


def exchange_detail(db: Session, ex: Exchange) -> dict:
    """办理单详情：显式呈现当前可用票、临占与信用，以及实际资金流水。"""
    old_ticket = db.get(Ticket, ex.old_ticket_id)
    old_order = db.get(Order, ex.old_order_id)
    old_perf = db.get(Performance, old_ticket.performance_id) if old_ticket else None
    new_order = db.get(Order, ex.new_order_id) if ex.new_order_id else None
    new_ticket = db.get(Ticket, ex.new_ticket_id) if ex.new_ticket_id else None
    credit = db.get(Credit, ex.credit_id) if ex.credit_id else None
    target_perf = (
        db.get(Performance, ex.target_performance_id)
        if ex.target_performance_id
        else None
    )

    payments = []
    if new_order is not None:
        from .payments import _receipt_dict

        payments = [_receipt_dict(r) for r in new_order.payments]

    refund_tasks = []
    for oid in {ex.old_order_id, ex.new_order_id} - {None}:
        for t in db.scalars(
            select(RefundTask).where(RefundTask.order_id == oid)
        ).all():
            refund_tasks.append(
                {
                    "id": t.id,
                    "order_id": t.order_id,
                    "amount_cents": t.amount_cents,
                    "status": t.status,
                    "reason": t.reason,
                }
            )

    return {
        "id": ex.id,
        "exchange_no": ex.exchange_no,
        "mode": ex.mode,
        "status": ex.status,
        "reason": ex.reason,
        "terms": TERMS[ex.mode],
        "old": {
            "ticket_code": old_ticket.ticket_code if old_ticket else None,
            "order_no": old_order.order_no if old_order else None,
            "performance_id": old_ticket.performance_id if old_ticket else None,
            "performance_title": old_perf.title if old_perf else None,
            "seat": _seat_label(db, ex.old_seat_id),
            "price_cents": ex.old_price_cents,
            # 旧票当前是否仍在可用集合（hold 路线确认前仍有效）
            "revoked": old_ticket.revoked if old_ticket else None,
            "checked_in": bool(old_ticket.checkins) if old_ticket else None,
        },
        "target": {
            "performance_id": ex.target_performance_id,
            "performance_title": target_perf.title if target_perf else None,
            "seat_id": ex.target_seat_id,
            "seat": _seat_label(db, ex.target_seat_id),
            "price_cents": ex.new_price_cents,
        }
        if ex.target_seat_id
        else None,
        "diff_cents": ex.diff_cents,
        "credit_applied_cents": ex.credit_applied_cents,
        "new_order": {
            "id": new_order.id,
            "order_no": new_order.order_no,
            "status": new_order.status,
            "amount_cents": new_order.amount_cents,
        }
        if new_order
        else None,
        "new_ticket": {
            "ticket_code": new_ticket.ticket_code,
            "revoked": new_ticket.revoked,
        }
        if new_ticket
        else None,
        "credit": {
            "id": credit.id,
            "credit_no": credit.credit_no,
            "amount_cents": credit.amount_cents,
            "remaining_cents": credit.remaining_cents,
            "status": credit.status,
        }
        if credit
        else None,
        "payments": payments,
        "refund_tasks": refund_tasks,
        "created_at": ex.created_at.isoformat() if ex.created_at else None,
        "closed_at": ex.closed_at.isoformat() if ex.closed_at else None,
    }


def get_exchange(db: Session, exchange_id: int) -> dict:
    return exchange_detail(db, _get(db, exchange_id))


def list_exchanges(db: Session) -> list[dict]:
    rows = db.scalars(select(Exchange).order_by(Exchange.id.desc())).all()
    return [exchange_detail(db, ex) for ex in rows]


def list_credits(db: Session) -> list[dict]:
    out = []
    for c in db.scalars(select(Credit).order_by(Credit.id.desc())).all():
        out.append(
            {
                "id": c.id,
                "credit_no": c.credit_no,
                "customer_name": c.customer_name,
                "exchange_id": c.exchange_id,
                "amount_cents": c.amount_cents,
                "remaining_cents": c.remaining_cents,
                "status": c.status,
                "created_at": c.created_at.isoformat() if c.created_at else None,
            }
        )
    return out


# ---------------------------------------------------------------- 内部工具


def _create_exchange_order(
    db: Session,
    performance_id: int,
    seat_id: int,
    zone_id: int,
    unit_price: int,
    amount_due: int,
    customer_name: str,
) -> Order:
    """换票新订单：单座原子占用（唯一索引冲突即整组退回），金额 = 本次应付差额。"""
    now = clock_svc.now(db)
    order = Order(
        order_no=_gen("ORD"),
        customer_name=customer_name,
        performance_id=performance_id,
        amount_cents=amount_due,  # 低价换高价只收差额；高价换低价为 0
        status="created",
        created_at=now,
        hold_expires_at=now + timedelta(minutes=HOLD_MINUTES),
    )
    db.add(order)
    db.flush()
    db.add(
        OrderSeat(
            order_id=order.id,
            performance_id=performance_id,
            seat_id=seat_id,
            unit_price_cents=unit_price,  # 票价事实：新座全价
            zone_id=zone_id,
            active=True,
        )
    )
    db.flush()
    return order


def _available_target(db: Session, performance_id: int, seat_id: int):
    """校验目标座位当前可售，返回 (seat_view, 单价)。被占/禁售/未定价一律 409。"""
    views = {v.id: v for v in seat_map(db, performance_id)}
    sv = views.get(seat_id)
    if sv is None:
        raise ExchangeError("目标座位不存在")
    if sv.blocked:
        raise ExchangeError("目标座位为禁售座")
    if sv.price_cents is None:
        raise ExchangeError("目标座位本场未定价")
    if sv.status != "available":
        raise ExchangeError("目标座位已被他人占用（目标售罄），请重新选择")
    return sv, sv.price_cents


def _release_new_order(db: Session, ex: Exchange, cause: str) -> None:
    """释放换票新订单的临占座位；已实际收款不抹掉，登记退款待办。"""
    if ex.new_order_id is None:
        return
    order = db.get(Order, ex.new_order_id)
    if order is None:
        return
    if order.status in ("created", "paying"):
        order.status = "canceled"
        order.canceled_at = clock_svc.now(db)
        for item in order.items:
            item.active = False
    # 防御：若补款凭据已成功（边界交错），已收款必须登记退款
    for r in order.payments:
        if r.status == "succeeded":
            dup = db.scalars(
                select(RefundTask).where(RefundTask.payment_id == r.id)
            ).first()
            if dup is None:
                db.add(
                    RefundTask(
                        order_id=order.id,
                        payment_id=r.id,
                        amount_cents=r.amount_cents,
                        status="pending",
                        reason=f"换票 {ex.exchange_no} {cause}，已收补款退还",
                    )
                )


def _restore_credit(db: Session, ex: Exchange) -> None:
    """credit 路线购买失败/撤销时，把已抵扣的信用额度退回。"""
    if ex.credit_id is None or ex.credit_applied_cents <= 0:
        return
    credit = db.get(Credit, ex.credit_id)
    if credit is not None and credit.status in ("available", "exhausted"):
        credit.remaining_cents += ex.credit_applied_cents
        credit.status = "available"
    ex.credit_applied_cents = 0


def _abort_hold(db: Session, ex: Exchange, reason: str) -> None:
    """hold 路线整体停止：释放新座临占，旧票保持原状（仍有效），已收款登记退款。"""
    _release_new_order(db, ex, reason)
    ex.status = "canceled"
    ex.reason = reason
    ex.closed_at = clock_svc.now(db)


def _complete_hold(db: Session, ex: Exchange) -> None:
    """差额收退确认后：原子停旧启新（同一事务）。"""
    old_ticket = db.get(Ticket, ex.old_ticket_id)
    old_order = db.get(Order, ex.old_order_id)
    new_order = db.get(Order, ex.new_order_id)
    now = clock_svc.now(db)

    # 停旧：旧票退出可用集合（旧检票码即刻失效）、旧座释放
    old_ticket.revoked = True
    for item in old_order.items:
        if item.seat_id == ex.old_seat_id and item.active:
            item.active = False
    # 启新：新订单转 paid 并按座发票（幂等，不多发）
    if new_order.status != "paid":
        new_order.status = "paid"
        new_order.paid_at = now
    issue_tickets(db, new_order)
    db.flush()
    ex.new_ticket_id = sorted(new_order.tickets, key=lambda t: t.id)[-1].id
    # 高价换低价：差额退款独立待办跟踪（不阻塞换票生效）
    if ex.diff_cents is not None and ex.diff_cents < 0:
        db.add(
            RefundTask(
                order_id=ex.old_order_id,
                payment_id=None,
                amount_cents=-ex.diff_cents,
                status="pending",
                reason=f"换票 {ex.exchange_no} 高价换低价，差额退款独立跟踪",
            )
        )
    ex.status = "completed"
    ex.reason = "差额收退确认，已原子停旧启新"
    ex.closed_at = now


# ---------------------------------------------------------------- 发起换票


def create_exchange(
    db: Session,
    ticket_code: str,
    mode: str,
    accept_terms: bool,
    idempotency_key: str | None = None,
    target_performance_id: int | None = None,
    target_seat_id: int | None = None,
) -> dict:
    sweep_expired_holds(db)
    if idempotency_key:
        hit = db.scalars(
            select(Exchange).where(Exchange.idempotency_key == idempotency_key)
        ).first()
        if hit is not None:
            return exchange_detail(db, hit)  # 同一办理重试：返回原办理单

    if not accept_terms:
        raise ExchangeError("发起换票前，观众须已知晓并接受两种保障边界（合同条款）")
    if mode not in TERMS:
        raise ExchangeError("未知换票路线")

    elig = check_eligibility(db, ticket_code)
    if not elig["eligible"]:
        raise ExchangeError(elig["reason"])

    ticket = db.scalars(
        select(Ticket).where(Ticket.ticket_code == ticket_code)
    ).first()
    old_order = db.get(Order, ticket.order_id)
    old_price = _ticket_unit_price(ticket)
    now = clock_svc.now(db)

    ex = Exchange(
        exchange_no=_gen("EXC"),
        mode=mode,
        old_ticket_id=ticket.id,
        old_order_id=old_order.id,
        old_seat_id=ticket.seat_id,
        old_price_cents=old_price,
        idempotency_key=idempotency_key,
        created_at=now,
    )

    if mode == "hold":
        # 保留原票等待：先临占新座，旧票继续有效
        if target_performance_id is None or target_seat_id is None:
            raise ExchangeError("保留原票等待路线须选定目标场次与目标座位")
        if target_performance_id == ticket.performance_id:
            raise ExchangeError("换票目标须为另一场次（本场内请走改签座位）")
        if db.get(Performance, target_performance_id) is None:
            raise ExchangeError("目标场次不存在")
        sv, new_price = _available_target(db, target_performance_id, target_seat_id)
        diff = new_price - old_price
        try:
            order = _create_exchange_order(
                db,
                target_performance_id,
                target_seat_id,
                sv.zone_id,
                new_price,
                max(0, diff),  # 只收差额；高价换低价无需补款
                old_order.customer_name,
            )
            ex.status = "awaiting_payment"
            ex.reason = "已临占新座并保留旧票，待差额收退确认"
            ex.target_performance_id = target_performance_id
            ex.target_seat_id = target_seat_id
            ex.new_price_cents = new_price
            ex.diff_cents = diff
            ex.new_order_id = order.id
            db.add(ex)
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ExchangeError("目标座位刚被他人抢先占用，本次未占用任何席位，请重新选择")
    else:
        # 先转可退信用：旧票停用、释放旧座、记等额可退信用
        ticket.revoked = True
        for item in old_order.items:
            if item.seat_id == ticket.seat_id and item.active:
                item.active = False
        credit = Credit(
            credit_no=_gen("CRD"),
            customer_name=old_order.customer_name,
            amount_cents=old_price,
            remaining_cents=old_price,
            status="available",
        )
        ex.status = "credit_issued"
        ex.reason = "旧票已停用并释放旧座，等额可退信用已立，可购买新座或退现金"
        db.add(credit)
        db.add(ex)
        try:
            db.flush()
            credit.exchange_id = ex.id
            ex.credit_id = credit.id
            db.commit()
        except IntegrityError:
            db.rollback()
            raise ExchangeError("该票已有进行中的换票办理，请勿重复发起")
    db.refresh(ex)
    return exchange_detail(db, ex)


# ---------------------------------------------------------------- hold 路线


def confirm_exchange(db: Session, exchange_id: int) -> dict:
    """hold 路线确认（差额 <= 0 时）：原子停旧启新。补款场景由支付成功自动完成。"""
    ex = _get(db, exchange_id)
    if ex.status == "completed":
        return exchange_detail(db, ex)  # 幂等：不多发新票
    if ex.mode != "hold" or ex.status != "awaiting_payment":
        raise ExchangeError(f"当前状态 {ex.status} 不能确认生效")
    old_ticket = db.get(Ticket, ex.old_ticket_id)
    if old_ticket.checkins:
        # 原票已检入：尚未生效的换票整体停止并释放其临占
        _abort_hold(db, ex, "原票已检入，换票整体停止并释放临占")
        db.commit()
        raise ExchangeError("原票已检入，本次换票已整体停止并释放临占")
    if ex.diff_cents is not None and ex.diff_cents > 0:
        raise ExchangeError("低价换高价须先完成差额补款，补款成功即自动生效")
    _complete_hold(db, ex)
    db.commit()
    db.refresh(ex)
    return exchange_detail(db, ex)


def cancel_exchange(db: Session, exchange_id: int) -> dict:
    """取消换票。重复取消幂等：不重复释放、不重复登记退款。"""
    ex = _get(db, exchange_id)
    if ex.status in TERMINAL_STATUSES:
        return exchange_detail(db, ex)  # 重复取消幂等
    if ex.mode == "hold":
        _abort_hold(db, ex, "售票员取消换票：临占释放，旧票仍有效")
    else:
        if ex.status == "credit_issued":
            raise ExchangeError("信用已立：请选择「恢复旧票」或「信用退现金」")
        # purchasing：撤销本次购买，释放新座、退回信用，可重新选位
        _release_new_order(db, ex, "撤销信用购买")
        _restore_credit(db, ex)
        ex.status = "credit_issued"
        ex.reason = "已撤销本次购买并释放新座，信用保留可重新选位"
    db.commit()
    db.refresh(ex)
    return exchange_detail(db, ex)


# ---------------------------------------------------------------- credit 路线


def purchase_with_credit(
    db: Session, exchange_id: int, target_performance_id: int, target_seat_id: int
) -> dict:
    """用可退信用购买新座：按普通票的原子留座与受理支付处理（信用抵扣 + 差额补款）。"""
    ex = _get(db, exchange_id)
    if ex.mode != "credit":
        raise ExchangeError("该办理不是信用路线")
    if ex.status == "completed":
        return exchange_detail(db, ex)  # 幂等：不多发新票
    if ex.status == "purchasing":
        return exchange_detail(db, ex)  # 同一办理重试：返回当前办理，不重复建单
    if ex.status != "credit_issued":
        raise ExchangeError(f"当前状态 {ex.status} 不能购买新座")

    credit = db.get(Credit, ex.credit_id)
    if credit is None or credit.status != "available" or credit.remaining_cents <= 0:
        raise ExchangeError("可退信用不可用")

    old_ticket = db.get(Ticket, ex.old_ticket_id)
    if target_performance_id == old_ticket.performance_id:
        raise ExchangeError("换票目标须为另一场次")
    if db.get(Performance, target_performance_id) is None:
        raise ExchangeError("目标场次不存在")
    sv, new_price = _available_target(db, target_performance_id, target_seat_id)

    applied = min(credit.remaining_cents, new_price)
    amount_due = new_price - applied
    now = clock_svc.now(db)
    try:
        order = _create_exchange_order(
            db,
            target_performance_id,
            target_seat_id,
            sv.zone_id,
            new_price,
            amount_due,
            credit.customer_name,
        )
        # 信用抵扣（购买失败/撤销时退回）
        credit.remaining_cents -= applied
        if credit.remaining_cents == 0:
            credit.status = "exhausted"
        ex.target_performance_id = target_performance_id
        ex.target_seat_id = target_seat_id
        ex.new_price_cents = new_price
        ex.diff_cents = new_price - ex.old_price_cents
        ex.credit_applied_cents = applied
        ex.new_order_id = order.id
        if amount_due == 0:
            # 信用全额覆盖：无需补款，直接生效出票
            order.status = "paid"
            order.paid_at = now
            issue_tickets(db, order)
            db.flush()
            ex.new_ticket_id = sorted(order.tickets, key=lambda t: t.id)[-1].id
            ex.status = "completed"
            ex.reason = "信用全额抵扣，新票已生效"
            ex.closed_at = now
        else:
            # 差额部分走支付模拟器受理（与普通票一致）
            ex.status = "purchasing"
            ex.reason = "已原子留座，信用已抵扣，待补差额（受理支付）"
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ExchangeError("目标座位刚被他人抢先占用，信用未动，请重新选择")
    db.refresh(ex)
    return exchange_detail(db, ex)


def revert_exchange(db: Session, exchange_id: int) -> dict:
    """恢复旧票：须旧座仍空方可重新占用，不能从后来购买者手里取回。"""
    ex = _get(db, exchange_id)
    if ex.mode != "credit" or ex.status != "credit_issued":
        raise ExchangeError(f"当前状态 {ex.status} 不能恢复旧票")
    credit = db.get(Credit, ex.credit_id)
    if credit is not None and credit.remaining_cents != credit.amount_cents:
        raise ExchangeError("信用已部分使用，不能恢复旧票")

    old_ticket = db.get(Ticket, ex.old_ticket_id)
    views = {v.id: v for v in seat_map(db, old_ticket.performance_id)}
    sv = views.get(ex.old_seat_id)
    if sv is None or sv.status != "available":
        raise ExchangeError("旧座位已被售出，不能从后来购买者手里取回；信用仍保留，可另选新座或退现金")

    old_order = db.get(Order, ex.old_order_id)
    for item in old_order.items:
        if item.seat_id == ex.old_seat_id:
            item.active = True  # 重新占用旧座
    old_ticket.revoked = False
    if credit is not None:
        credit.status = "revoked"
        credit.remaining_cents = 0
    ex.status = "reverted"
    ex.reason = "已恢复旧票并重新占用旧座，信用收回"
    ex.closed_at = clock_svc.now(db)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ExchangeError("旧座位刚被他人占用，恢复失败；信用仍保留")
    db.refresh(ex)
    return exchange_detail(db, ex)


def refund_credit(db: Session, credit_id: int) -> dict:
    """可退信用兑现：登记退款待办（独立跟踪），信用关闭。"""
    credit = db.get(Credit, credit_id)
    if credit is None:
        raise ExchangeError("信用不存在")
    if credit.status == "refunded":
        ex = db.get(Exchange, credit.exchange_id) if credit.exchange_id else None
        return exchange_detail(db, ex) if ex else {"credit_id": credit.id}
    if credit.status != "available":
        raise ExchangeError(f"信用当前状态 {credit.status}，不能退现金")
    ex = db.get(Exchange, credit.exchange_id) if credit.exchange_id else None
    amount = credit.remaining_cents
    credit.status = "refunded"
    credit.remaining_cents = 0
    if ex is not None:
        db.add(
            RefundTask(
                order_id=ex.old_order_id,
                payment_id=None,
                amount_cents=amount,
                status="pending",
                reason=f"换票 {ex.exchange_no} 可退信用兑现",
            )
        )
        if ex.status == "credit_issued":
            ex.status = "closed_refunded"
            ex.reason = "信用已退现金，办理关闭"
            ex.closed_at = clock_svc.now(db)
    db.commit()
    if ex is not None:
        db.refresh(ex)
        return exchange_detail(db, ex)
    return {"credit_id": credit.id}


# ---------------------------------------------------------------- 联动（供支付/检票/清扫/订单调用）


def _exchange_of_new_order(db: Session, order_id: int) -> Exchange | None:
    return db.scalars(
        select(Exchange).where(
            Exchange.new_order_id == order_id,
            Exchange.status.in_(ACTIVE_STATUSES),
        )
    ).first()


def on_payment_succeeded(db: Session, order: Order) -> None:
    """补款支付正常成功：hold 路线原子停旧启新；credit 路线完成购买。"""
    ex = _exchange_of_new_order(db, order.id)
    if ex is None:
        return
    if ex.mode == "hold":
        _complete_hold(db, ex)
    else:
        db.flush()
        ex.new_ticket_id = sorted(order.tickets, key=lambda t: t.id)[-1].id
        ex.status = "completed"
        ex.reason = "差额补款成功，新票已生效"
        ex.closed_at = clock_svc.now(db)


def on_new_order_released(db: Session, order: Order, cause: str) -> None:
    """换票新订单的座位被释放（补款失败/撤销、留座超时、订单取消）。"""
    ex = _exchange_of_new_order(db, order.id)
    if ex is None:
        return
    if ex.mode == "hold":
        _abort_hold(db, ex, f"{cause}：换票终止，临占释放，旧票仍有效")
    else:
        _restore_credit(db, ex)
        ex.status = "credit_issued"
        ex.reason = f"{cause}：已释放新座，信用保留可重新选位"


def on_ticket_checked_in(db: Session, ticket: Ticket) -> None:
    """原票首次检入成功：尚未生效的换票整体停止并释放其临占。"""
    ex = _active_exchange_of_ticket(db, ticket.id)
    if ex is None:
        return
    if ex.mode == "hold":
        _abort_hold(db, ex, "原票已检入，换票整体停止并释放临占")


def guard_order_refund(db: Session, order: Order) -> None:
    """已支付订单撤销退款前：票款价值已随换票转移的，禁止直接撤销（防双重退款）。"""
    locked = db.scalars(
        select(Exchange).where(
            Exchange.old_order_id == order.id,
            Exchange.status.in_(
                ("awaiting_payment", "credit_issued", "purchasing", "completed", "closed_refunded")
            ),
        )
    ).first()
    if locked is not None:
        from .payments import PaymentError

        raise PaymentError(
            f"该订单存在换票办理（{locked.exchange_no}，状态 {locked.status}），"
            "票款价值已转移，不能直接撤销退款；请先处理换票办理"
        )


def compensate_completed_exchange(db: Session, order: Order) -> None:
    """已完成换票的新订单被撤销退款：补款照退（支付服务已登记），
    旧票价值等额转为可退信用，保证观众「不无票无款」。"""
    ex = db.scalars(
        select(Exchange).where(
            Exchange.new_order_id == order.id, Exchange.status == "completed"
        )
    ).first()
    if ex is None:
        return
    credit = Credit(
        credit_no=_gen("CRD"),
        customer_name=order.customer_name,
        exchange_id=ex.id,
        amount_cents=ex.old_price_cents,
        remaining_cents=ex.old_price_cents,
        status="available",
    )
    db.add(credit)
    db.flush()
    ex.reason = (ex.reason or "") + f"；新订单已撤销退款，旧票价值转为可退信用 {credit.credit_no}"
