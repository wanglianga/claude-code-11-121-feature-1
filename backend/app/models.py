from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VenueSeat(Base):
    """场馆座位身份。排/列/过道/禁售分别保存。"""

    __tablename__ = "venue_seat"

    id: Mapped[int] = mapped_column(primary_key=True)
    row_label: Mapped[str] = mapped_column(String(8), index=True)
    col_no: Mapped[int] = mapped_column(Integer)
    # 过道标记：该座位与同排前一列号之间存在过道（首列可为 False）
    aisle_before: Mapped[bool] = mapped_column(Boolean, default=False)
    # 禁售（如视线受阻/设备位），永不参与售卖与推荐
    blocked: Mapped[bool] = mapped_column(Boolean, default=False)
    # 用于稳定排序的座位身份序号（同排即列号；全局唯一兜底）
    seat_identity: Mapped[int] = mapped_column(Integer, unique=True)

    __table_args__ = (
        UniqueConstraint("row_label", "col_no", name="uq_venue_seat_row_col"),
    )


class PriceZone(Base):
    __tablename__ = "price_zone"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(64))
    price_cents: Mapped[int] = mapped_column(Integer)  # 整数分
    color: Mapped[str] = mapped_column(String(16), default="#888")


class Performance(Base):
    __tablename__ = "performance"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    show_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # 每个座位在本场的价区（座位身份 × 场次共同决定售卖属性）
    seat_prices: Mapped[list["SeatPrice"]] = relationship(
        back_populates="performance", cascade="all, delete-orphan"
    )


class SeatPrice(Base):
    __tablename__ = "seat_price"

    id: Mapped[int] = mapped_column(primary_key=True)
    performance_id: Mapped[int] = mapped_column(
        ForeignKey("performance.id", ondelete="CASCADE"), index=True
    )
    seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"), index=True)
    zone_id: Mapped[int] = mapped_column(ForeignKey("price_zone.id"))

    performance: Mapped[Performance] = relationship(back_populates="seat_prices")

    __table_args__ = (
        UniqueConstraint("performance_id", "seat_id", name="uq_seat_price_perf_seat"),
    )


class Order(Base):
    __tablename__ = "ticket_order"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(64))
    performance_id: Mapped[int] = mapped_column(
        ForeignKey("performance.id"), index=True
    )
    # 留座时固定的总价（整数分）
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    # created 已留座 -> paying 支付中 -> paid 已支付 -> refunded 已退款
    #                 └ canceled 用户取消；expired 留座超时释放
    status: Mapped[str] = mapped_column(String(16), default="created", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    hold_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    paid_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    canceled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    items: Mapped[list["OrderSeat"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    payments: Mapped[list["PaymentReceipt"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    tickets: Mapped[list["Ticket"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )
    refund_tasks: Mapped[list["RefundTask"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


class OrderSeat(Base):
    """座位以「场馆座位身份 × 场次」共同占用。"""

    __tablename__ = "order_seat"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("ticket_order.id", ondelete="CASCADE"), index=True
    )
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"))
    seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"))
    # 留座时固定的单价（整数分）
    unit_price_cents: Mapped[int] = mapped_column(Integer)
    zone_id: Mapped[int] = mapped_column(ForeignKey("price_zone.id"))

    order: Mapped[Order] = relationship(back_populates="items")

    __table_args__ = (
        # 仅活跃占用（留座/支付中/已支付）参与唯一约束，
        # 已取消/已超时/已退款的历史行不再挡座，可被再次售出。
        Index(
            "uq_active_seat_perf",
            "performance_id",
            "seat_id",
            unique=True,
            postgresql_where="active",
        ),
    )

    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class PaymentReceipt(Base):
    """支付模拟器受理凭据，可凭原请求查询。"""

    __tablename__ = "payment_receipt"

    id: Mapped[int] = mapped_column(primary_key=True)
    payment_no: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer)
    # accepted 已受理 -> processing 支付中 -> succeeded / failed / canceled
    status: Mapped[str] = mapped_column(String(16), default="accepted", index=True)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)

    order: Mapped[Order] = relationship(back_populates="payments")


class RefundTask(Base):
    """退款待办：成功与取消交错、换票差额退款、可退信用兑现等产生的待退款项。

    独立跟踪实际资金：pending 待办理 -> done 已退；failed 退款失败可重试，不丢款。
    """

    __tablename__ = "refund_task"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    # 换票差额退款/信用兑现没有对应支付凭据，允许为空
    payment_id: Mapped[int | None] = mapped_column(
        ForeignKey("payment_receipt.id"), nullable=True
    )
    amount_cents: Mapped[int] = mapped_column(Integer)
    # pending 待办理 / done 已退 / failed 退款失败（可重试）
    status: Mapped[str] = mapped_column(String(16), default="pending")
    reason: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    done_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    order: Mapped[Order] = relationship(back_populates="refund_tasks")


class Ticket(Base):
    """成功订单按座位生成独立票，每票独立码、独立检入。"""

    __tablename__ = "ticket"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_code: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"), index=True)
    seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"))
    # 退款后停用，检票拒绝
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    order: Mapped[Order] = relationship(back_populates="tickets")
    checkins: Mapped[list["CheckIn"]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan"
    )


class CheckIn(Base):
    __tablename__ = "checkin"

    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("ticket.id", ondelete="CASCADE"), index=True
    )
    performance_id: Mapped[int] = mapped_column(ForeignKey("performance.id"))
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    gate: Mapped[str] = mapped_column(String(32), default="A")

    ticket: Mapped[Ticket] = relationship(back_populates="checkins")

    __table_args__ = (
        UniqueConstraint("ticket_id", name="uq_one_checkin_per_ticket"),
    )


class SimClock(Base):
    """单行可推进的模拟时钟。now 为空表示跟随真实 UTC。"""

    __tablename__ = "sim_clock"

    id: Mapped[int] = mapped_column(primary_key=True)
    now: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow
    )


class Credit(Base):
    """可退信用：换票（信用路线）把旧票停用后登记的等额信用，

    可用于购买新座（按普通票的原子留座与受理支付抵扣），也可申请退现金。
    """

    __tablename__ = "credit"

    id: Mapped[int] = mapped_column(primary_key=True)
    credit_no: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    customer_name: Mapped[str] = mapped_column(String(64))
    exchange_id: Mapped[int | None] = mapped_column(
        ForeignKey("exchange.id"), nullable=True, index=True
    )
    # 面额（= 旧票单价）与当前剩余（部分抵扣后余额保留，可继续用或退）
    amount_cents: Mapped[int] = mapped_column(Integer)
    remaining_cents: Mapped[int] = mapped_column(Integer)
    # available 可用 / exhausted 已用完 / refunded 已转退款 / revoked 恢复旧票时收回
    status: Mapped[str] = mapped_column(String(16), default="available", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Exchange(Base):
    """换票办理单：一次办理 = 一张旧票 -> 一个目标新座位。

    两条路线（发起时选定，合同已明示两种保障边界、观众已接受）：
    - hold   保留原票等待：先临占新座并保留旧票，差额收退确认后原子停旧启新；
             代价是新旧两处席位在确认前都不能卖。
    - credit 先转可退信用：旧票停用、释放旧座、记等额可退信用，再购买新座；
             少占席位，但目标可能被抢，需要重新选位（信用不丢）。

    状态机：
      hold   路线：awaiting_payment -> completed / canceled
      credit 路线：credit_issued -> purchasing -> completed
                   credit_issued -> reverted（恢复旧票）/ closed_refunded（信用已退）
    """

    __tablename__ = "exchange"

    id: Mapped[int] = mapped_column(primary_key=True)
    exchange_no: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    mode: Mapped[str] = mapped_column(String(8))  # hold / credit
    status: Mapped[str] = mapped_column(String(20), default="awaiting_payment", index=True)
    reason: Mapped[str] = mapped_column(String(255), default="")

    # 旧票快照（换出方）
    old_ticket_id: Mapped[int] = mapped_column(ForeignKey("ticket.id"), index=True)
    old_order_id: Mapped[int] = mapped_column(ForeignKey("ticket_order.id"), index=True)
    old_seat_id: Mapped[int] = mapped_column(ForeignKey("venue_seat.id"))
    old_price_cents: Mapped[int] = mapped_column(Integer)

    # 目标快照（换入方；credit 路线在购买新座时确定）
    target_performance_id: Mapped[int | None] = mapped_column(
        ForeignKey("performance.id"), nullable=True
    )
    target_seat_id: Mapped[int | None] = mapped_column(
        ForeignKey("venue_seat.id"), nullable=True
    )
    new_price_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # 差额 = 新座价 - 旧票价；正=待补款，负=待退款（独立退款待办跟踪）
    diff_cents: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # 新旧替换关系与资金关联
    new_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("ticket_order.id"), nullable=True, index=True
    )
    new_ticket_id: Mapped[int | None] = mapped_column(
        ForeignKey("ticket.id"), nullable=True
    )
    credit_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # -> credit.id（避免循环外键）
    credit_applied_cents: Mapped[int] = mapped_column(Integer, default=0)

    # 发起幂等键：同一办理重试不得多发新票
    idempotency_key: Mapped[str | None] = mapped_column(
        String(64), nullable=True, unique=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        # 同一旧票同时只允许一个进行中的换票办理
        Index(
            "uq_active_exchange_ticket",
            "old_ticket_id",
            unique=True,
            postgresql_where=text(
                "status IN ('awaiting_payment','credit_issued','purchasing')"
            ),
        ),
    )
