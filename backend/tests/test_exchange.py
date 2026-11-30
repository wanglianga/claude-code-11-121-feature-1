"""换票办理：两条路线（保留原票等待 / 先转可退信用）与全部边界场景。

对应题目：
- 仅已付且未检入、未退款的票可进入办理；
- hold 路线临占新座能拒绝第二人；credit 路线失去目标但保住信用；不能无票无款；
- 信用购买按普通票原子留座与受理支付；恢复旧票须旧座仍空；
- 低价换高价只收差额；高价换低价退款独立跟踪；已实际收款不随取消抹掉；
- 同一办理重试不多发新票；旧检票码停用后不可再检入；
- 原票已检入则未生效换票整体停止并释放临占。
"""
from datetime import datetime, timedelta, timezone

import pytest

from app.models import Performance, PriceZone, SeatPrice, VenueSeat
from app.services import checkin as checkin_svc
from app.services import exchange as ex_svc
from app.services import payments as pay
from app.services.exchange import ExchangeError
from app.services.orders import SeatConflict, create_hold
from app.services.payments import PaymentError
from app.services.seats import seat_map


@pytest.fixture()
def two_perfs(db):
    """两场（首场/次场）× 两价区（VIP 8800 / STD 5800），4 排×8 座无禁售。"""
    vip = PriceZone(code="VIP", name="贵宾区", price_cents=8800, color="#d97706")
    std = PriceZone(code="STD", name="普通区", price_cents=5800, color="#2563eb")
    db.add_all([vip, std])
    db.flush()
    seats = {}
    for r_idx, row in enumerate(["A", "B", "C", "D"]):
        for col in range(1, 9):
            s = VenueSeat(
                row_label=row,
                col_no=col,
                aisle_before=col in (3, 7),
                blocked=False,
                seat_identity=(r_idx + 1) * 100 + col,
            )
            seats[(row, col)] = s
            db.add(s)
    db.flush()
    t0 = datetime(2026, 12, 5, 19, 30, tzinfo=timezone.utc)
    p1 = Performance(title="首场", show_time=t0)
    p2 = Performance(title="次场", show_time=t0 + timedelta(days=1))
    db.add_all([p1, p2])
    db.flush()
    for perf in (p1, p2):
        for (row, col), s in seats.items():
            zone = vip if row in "ABC" else std
            db.add(SeatPrice(performance_id=perf.id, seat_id=s.id, zone_id=zone.id))
    db.commit()
    return p1, p2, seats, vip, std


def _paid_ticket(db, perf_id, seat, customer="观众甲"):
    """买一张已支付的票，返回 (order, ticket)。"""
    order = create_hold(db, perf_id, [seat.id], customer)
    r = pay.submit(db, order.id, f"buy-{order.id}")
    pay.succeed(db, r["payment_no"])
    db.refresh(order)
    return order, order.tickets[0]


def _seat_status(db, perf_id, seat_id):
    return {v.id: v for v in seat_map(db, perf_id)}[seat_id].status


# ---------------------------------------------------------------- hold 路线


def test_hold_upgrade_full_flow(db, two_perfs):
    """低价换高价（5800->8800）：临占新座、保留旧票、补差额 3000 后原子停旧启新。"""
    p1, p2, seats, vip, std = two_perfs
    old_order, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    target = seats[("A", 1)]

    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, "idem-h1",
        target_performance_id=p2.id, target_seat_id=target.id,
    )
    assert ex["status"] == "awaiting_payment"
    assert ex["diff_cents"] == 3000  # 只收差额
    assert ex["old"]["revoked"] is False  # 旧票仍有效（保障仍在）

    # 新座已临占：第二人申请同一座位被拒（普通购票与再次换票都拒）
    assert _seat_status(db, p2.id, target.id) == "held"
    with pytest.raises(SeatConflict):
        create_hold(db, p2.id, [target.id], "第二人")
    with pytest.raises(ExchangeError):
        ex_svc.create_exchange(
            db, old_ticket.ticket_code, "hold", True, "idem-h2",
            target_performance_id=p2.id, target_seat_id=seats[("A", 2)].id,
        )

    # 补款：凭据金额 = 差额 3000，成功即自动完成换票
    r = pay.submit(db, ex["new_order"]["id"], "topup-h1")
    assert r["amount_cents"] == 3000
    pay.succeed(db, r["payment_no"])

    ex = ex_svc.get_exchange(db, ex["id"])
    assert ex["status"] == "completed"
    db.refresh(old_ticket)
    assert old_ticket.revoked is True  # 旧票退出可用集合
    assert _seat_status(db, p1.id, seats[("D", 1)].id) == "available"  # 旧座释放
    assert _seat_status(db, p2.id, target.id) == "sold"  # 新座售出
    assert ex["new_ticket"] is not None

    # 旧检票码停用后不可再检入（即使离线页面仍显示旧码）
    deny = checkin_svc.check_in(db, old_ticket.ticket_code, p1.id)
    assert deny["allowed"] is False
    # 新票可正常检入
    ok = checkin_svc.check_in(db, ex["new_ticket"]["ticket_code"], p2.id)
    assert ok["allowed"] is True


def test_hold_downgrade_refund_tracked(db, two_perfs):
    """高价换低价（8800->5800）：差额退款独立待办跟踪，不阻塞换票生效。"""
    p1, p2, seats, vip, std = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("A", 1)])
    target = seats[("D", 1)]

    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=target.id,
    )
    assert ex["diff_cents"] == -3000
    ex = ex_svc.confirm_exchange(db, ex["id"])
    assert ex["status"] == "completed"
    # 差额退款独立待办：金额 3000，pending 待办理
    refunds = [r for r in ex["refund_tasks"] if r["amount_cents"] == 3000]
    assert len(refunds) == 1 and refunds[0]["status"] == "pending"
    done = pay.process_refund(db, refunds[0]["id"])
    assert done["status"] == "done"


def test_hold_eligibility_and_terms(db, two_perfs):
    """仅已付且未检入、未退款的票可办理；未接受合同边界不得发起。"""
    p1, p2, seats, _, _ = two_perfs
    # 已检入的票
    _, t_checked = _paid_ticket(db, p1.id, seats[("D", 1)])
    checkin_svc.check_in(db, t_checked.ticket_code, p1.id)
    # 已退款停用的票
    order2, t_refunded = _paid_ticket(db, p1.id, seats[("D", 2)])
    r2 = pay.list_receipts(db, order2.id)[0]
    pay.cancel(db, r2["payment_no"])

    for code in (t_checked.ticket_code, t_refunded.ticket_code, "NO-SUCH-TKT"):
        elig = ex_svc.check_eligibility(db, code)
        assert elig["eligible"] is False
        with pytest.raises(ExchangeError):
            ex_svc.create_exchange(
                db, code, "hold", True, None,
                target_performance_id=p2.id, target_seat_id=seats[("A", 1)].id,
            )
    # 未接受合同边界
    _, t3 = _paid_ticket(db, p1.id, seats[("D", 3)])
    with pytest.raises(ExchangeError):
        ex_svc.create_exchange(
            db, t3.ticket_code, "hold", False, None,
            target_performance_id=p2.id, target_seat_id=seats[("A", 1)].id,
        )


def test_hold_target_sold_out(db, two_perfs):
    """目标售罄：目标座位已被占时发起被拒，不占任何席位。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    create_hold(db, p2.id, [seats[("A", 1)].id], "他人")  # 目标被占
    with pytest.raises(ExchangeError):
        ex_svc.create_exchange(
            db, old_ticket.ticket_code, "hold", True, None,
            target_performance_id=p2.id, target_seat_id=seats[("A", 1)].id,
        )
    # 旧票毫发无损，仍有效
    db.refresh(old_ticket)
    assert old_ticket.revoked is False


def test_hold_cancel_releases_and_idempotent(db, two_perfs):
    """取消换票：临占释放、旧票仍有效；重复取消幂等，不重复释放/退款。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    target = seats[("A", 1)]
    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=target.id,
    )
    ex = ex_svc.cancel_exchange(db, ex["id"])
    assert ex["status"] == "canceled"
    assert _seat_status(db, p2.id, target.id) == "available"  # 临占释放
    db.refresh(old_ticket)
    assert old_ticket.revoked is False  # 旧票仍有效
    # 重复取消幂等：状态不变、无新增退款待办
    again = ex_svc.cancel_exchange(db, ex["id"])
    assert again["status"] == "canceled"
    assert again["refund_tasks"] == []


def test_hold_lost_notification_and_late_success(db, two_perfs):
    """补款成功丢通知：幂等重发同一凭据；取消后晚到成功 -> 退款待办，已收款不抹掉。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=seats[("A", 1)].id,
    )
    # 丢通知：同幂等键重发只产生一笔受理
    r1 = pay.submit(db, ex["new_order"]["id"], "topup-lost")
    r2 = pay.submit(db, ex["new_order"]["id"], "topup-lost")
    assert r1["payment_no"] == r2["payment_no"]
    # 观众等不及先取消换票（临占释放、旧票仍有效）
    ex_svc.cancel_exchange(db, ex["id"])
    assert _seat_status(db, p2.id, seats[("A", 1)].id) == "available"
    # 成功通知晚到：已实际收款不抹掉 -> 退款待办，座位不重占
    pay.succeed(db, r1["payment_no"], "成功通知晚到")
    refunds = pay.list_refunds(db)
    assert len(refunds) == 1 and refunds[0]["amount_cents"] == 3000
    assert _seat_status(db, p2.id, seats[("A", 1)].id) == "available"
    db.refresh(old_ticket)
    assert old_ticket.revoked is False  # 旧票仍有效：有票有款可退


def test_hold_checkin_race_aborts_exchange(db, two_perfs):
    """换票与原票扫码竞争：原票一旦检入，未生效换票整体停止并释放临占。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    target = seats[("A", 1)]
    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=target.id,
    )
    # 换票办理中，观众持原票扫码入场（hold 路线旧票仍有效，放行）
    ok = checkin_svc.check_in(db, old_ticket.ticket_code, p1.id)
    assert ok["allowed"] is True
    # 换票整体停止：临占释放
    ex = ex_svc.get_exchange(db, ex["id"])
    assert ex["status"] == "canceled"
    assert "检入" in ex["reason"]
    assert _seat_status(db, p2.id, target.id) == "available"
    # 再确认也无效
    with pytest.raises(ExchangeError):
        ex_svc.confirm_exchange(db, ex["id"])


# ---------------------------------------------------------------- credit 路线


def test_credit_full_flow_zero_topup(db, two_perfs):
    """信用路线：旧票停用、旧座释放、等额信用；信用全额抵扣直接出新票。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex = ex_svc.create_exchange(db, old_ticket.ticket_code, "credit", True, "idem-c1")
    assert ex["status"] == "credit_issued"
    db.refresh(old_ticket)
    assert old_ticket.revoked is True  # 旧票立即退出可用集合
    assert _seat_status(db, p1.id, seats[("D", 1)].id) == "available"  # 旧座释放
    assert ex["credit"]["remaining_cents"] == 5800  # 等额可退信用

    # 信用购买同价新座（5800）：全额抵扣，无需补款，直接生效
    ex = ex_svc.purchase_with_credit(db, ex["id"], p2.id, seats[("D", 5)].id)
    assert ex["status"] == "completed"
    assert ex["new_ticket"] is not None
    assert ex["credit"]["remaining_cents"] == 0
    ok = checkin_svc.check_in(db, ex["new_ticket"]["ticket_code"], p2.id)
    assert ok["allowed"] is True


def test_credit_target_snatched_but_credit_safe(db, two_perfs):
    """信用路线尚未占位：目标被抢则失去目标，但 5800 信用必须保住，可重新选位。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex = ex_svc.create_exchange(db, old_ticket.ticket_code, "credit", True, None)
    # 目标 A1 被他人买走
    create_hold(db, p2.id, [seats[("A", 1)].id], "他人")
    with pytest.raises(ExchangeError):
        ex_svc.purchase_with_credit(db, ex["id"], p2.id, seats[("A", 1)].id)
    # 信用分文未动
    ex = ex_svc.get_exchange(db, ex["id"])
    assert ex["status"] == "credit_issued"
    assert ex["credit"]["remaining_cents"] == 5800
    # 重新选位成功
    ex = ex_svc.purchase_with_credit(db, ex["id"], p2.id, seats[("A", 2)].id)
    assert ex["status"] in ("purchasing", "completed")


def test_credit_purchase_with_topup_atomic_payment(db, two_perfs):
    """信用购票仍按普通票原子留座与受理支付：信用 5800 购 8800，补差额 3000。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex = ex_svc.create_exchange(db, old_ticket.ticket_code, "credit", True, None)
    ex = ex_svc.purchase_with_credit(db, ex["id"], p2.id, seats[("A", 1)].id)
    assert ex["status"] == "purchasing"
    assert ex["credit_applied_cents"] == 5800
    # 新座已原子留座，他人不可占
    assert _seat_status(db, p2.id, seats[("A", 1)].id) == "held"
    # 差额走支付模拟器受理：凭据金额 = 3000
    r = pay.submit(db, ex["new_order"]["id"], "credit-topup")
    assert r["amount_cents"] == 3000
    pay.succeed(db, r["payment_no"])
    ex = ex_svc.get_exchange(db, ex["id"])
    assert ex["status"] == "completed"
    assert ex["new_ticket"] is not None
    # 补款失败路径：另起一笔，失败后信用退回、可重新选位
    _, t2 = _paid_ticket(db, p1.id, seats[("D", 2)])
    ex2 = ex_svc.create_exchange(db, t2.ticket_code, "credit", True, None)
    ex2 = ex_svc.purchase_with_credit(db, ex2["id"], p2.id, seats[("A", 3)].id)
    r2 = pay.submit(db, ex2["new_order"]["id"], "credit-topup-2")
    pay.fail(db, r2["payment_no"], "余额不足")
    ex2 = ex_svc.get_exchange(db, ex2["id"])
    assert ex2["status"] == "credit_issued"
    assert ex2["credit"]["remaining_cents"] == 5800  # 信用退回
    assert _seat_status(db, p2.id, seats[("A", 3)].id) == "available"


def test_credit_revert_requires_seat_free(db, two_perfs):
    """恢复旧票：旧座仍空可重新占用；旧座已售则不能从后来购买者手里取回。"""
    p1, p2, seats, _, _ = two_perfs
    # 情形一：旧座仍空 -> 恢复成功
    _, t1 = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex1 = ex_svc.create_exchange(db, t1.ticket_code, "credit", True, None)
    ex1 = ex_svc.revert_exchange(db, ex1["id"])
    assert ex1["status"] == "reverted"
    db.refresh(t1)
    assert t1.revoked is False
    assert _seat_status(db, p1.id, seats[("D", 1)].id) == "sold"  # 重新占用
    # 旧票恢复后可正常检入
    assert checkin_svc.check_in(db, t1.ticket_code, p1.id)["allowed"] is True

    # 情形二：旧座已被后来购买者买走 -> 拒绝恢复，信用保留
    _, t2 = _paid_ticket(db, p1.id, seats[("D", 2)])
    ex2 = ex_svc.create_exchange(db, t2.ticket_code, "credit", True, None)
    _paid_ticket(db, p1.id, seats[("D", 2)], "后来者")  # 旧座被买走
    with pytest.raises(ExchangeError):
        ex_svc.revert_exchange(db, ex2["id"])
    ex2 = ex_svc.get_exchange(db, ex2["id"])
    assert ex2["status"] == "credit_issued"
    assert ex2["credit"]["remaining_cents"] == 5800  # 信用保住


def test_credit_refund_to_cash(db, two_perfs):
    """可退信用兑现：登记退款待办独立跟踪，办理关闭。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex = ex_svc.create_exchange(db, old_ticket.ticket_code, "credit", True, None)
    ex = ex_svc.refund_credit(db, ex["credit"]["id"])
    assert ex["status"] == "closed_refunded"
    refunds = pay.list_refunds(db)
    assert len(refunds) == 1 and refunds[0]["amount_cents"] == 5800


# ---------------------------------------------------------------- 幂等与资金守恒


def test_idempotent_create_and_confirm(db, two_perfs):
    """同一办理重试不得多发新票：幂等键重发返回原办理；重复确认不重复出票。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("A", 1)])
    kwargs = dict(
        mode="hold", accept_terms=True, idempotency_key="same-key",
        target_performance_id=p2.id, target_seat_id=seats[("D", 1)].id,
    )
    e1 = ex_svc.create_exchange(db, old_ticket.ticket_code, **kwargs)
    e2 = ex_svc.create_exchange(db, old_ticket.ticket_code, **kwargs)
    assert e1["exchange_no"] == e2["exchange_no"]
    assert len(ex_svc.list_exchanges(db)) == 1
    # 重复确认：新票只发一次
    ex_svc.confirm_exchange(db, e1["id"])
    done = ex_svc.confirm_exchange(db, e1["id"])
    assert done["status"] == "completed"
    from app.models import Order

    new_order = db.get(Order, done["new_order"]["id"])
    assert len(new_order.tickets) == 1


def test_old_order_refund_blocked_during_and_after_exchange(db, two_perfs):
    """旧订单在换票进行中/完成后不可直接撤销退款（防同一票款退两次）。"""
    p1, p2, seats, _, _ = two_perfs
    old_order, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    old_receipt = pay.list_receipts(db, old_order.id)[0]
    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=seats[("A", 1)].id,
    )
    with pytest.raises(PaymentError):
        pay.cancel(db, old_receipt["payment_no"])
    # 换票完成后仍不可直接撤销（价值已转移到新票）
    r = pay.submit(db, ex["new_order"]["id"], "topup-g")
    pay.succeed(db, r["payment_no"])
    with pytest.raises(PaymentError):
        pay.cancel(db, old_receipt["payment_no"])


def test_completed_exchange_new_order_cancel_compensates(db, two_perfs):
    """换票完成后新订单被撤销：补款照退 + 旧票价值转可退信用，不无票无款。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=seats[("A", 1)].id,
    )
    r = pay.submit(db, ex["new_order"]["id"], "topup-c")
    pay.succeed(db, r["payment_no"])
    # 撤销新订单（售后）：补款 3000 退 + 旧票价值 5800 转信用
    pay.cancel(db, r["payment_no"])
    refunds = [x for x in pay.list_refunds(db) if x["amount_cents"] == 3000]
    assert len(refunds) == 1
    credits = ex_svc.list_credits(db)
    assert len(credits) == 1 and credits[0]["remaining_cents"] == 5800


def test_refund_fail_and_retry(db, two_perfs):
    """退款失败：标记 failed 不丢款，可重试至成功；重复办理幂等。"""
    p1, p2, seats, _, _ = two_perfs
    _, old_ticket = _paid_ticket(db, p1.id, seats[("A", 1)])
    ex = ex_svc.create_exchange(
        db, old_ticket.ticket_code, "hold", True, None,
        target_performance_id=p2.id, target_seat_id=seats[("D", 1)].id,
    )
    ex = ex_svc.confirm_exchange(db, ex["id"])
    rid = ex["refund_tasks"][0]["id"]
    failed = pay.process_refund(db, rid, simulate_fail=True)
    assert failed["status"] == "failed"  # 渠道失败，待办仍在
    retry = pay.process_refund(db, rid)
    assert retry["status"] == "done"
    again = pay.process_refund(db, rid)
    assert again["status"] == "done"  # 幂等


# ---------------------------------------------------------------- HTTP 层


def test_exchange_http_flow(client, two_perfs, db):
    """HTTP 全链路：资格查询 -> 发起 -> 状态呈现 -> 目标场次校验。"""
    p1, p2, seats, _, _ = two_perfs
    _, ticket = _paid_ticket(db, p1.id, seats[("D", 1)])
    code = ticket.ticket_code

    r = client.get(f"/exchanges/eligibility/{code}")
    assert r.status_code == 200 and r.json()["eligible"] is True

    r = client.post(
        "/exchanges",
        json={
            "ticket_code": code,
            "mode": "hold",
            "accept_terms": True,
            "target_performance_id": p2.id,
            "target_seat_id": seats[("A", 1)].id,
        },
    )
    assert r.status_code == 200
    ex = r.json()
    assert ex["status"] == "awaiting_payment"

    # 目标场次必须不同
    r = client.post(
        "/exchanges",
        json={
            "ticket_code": code,
            "mode": "hold",
            "accept_terms": True,
            "target_performance_id": p1.id,
            "target_seat_id": seats[("D", 2)].id,
        },
    )
    assert r.status_code == 409
