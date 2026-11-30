from datetime import datetime

from pydantic import BaseModel, Field


class HoldRequest(BaseModel):
    performance_id: int
    seat_ids: list[int] = Field(min_length=1)
    customer_name: str = "观众"


class RecommendQuery(BaseModel):
    party_size: int = Field(ge=1)
    zone_code: str | None = None


class PaymentSubmit(BaseModel):
    order_id: int
    idempotency_key: str | None = None


class PaymentAction(BaseModel):
    note: str | None = None


class CheckInRequest(BaseModel):
    ticket_code: str
    performance_id: int
    gate: str = "A"


class ClockSet(BaseModel):
    now: datetime | None = None  # null = 跟随真实时间


class ClockAdvance(BaseModel):
    minutes: int = Field(ge=1)


class ExchangeCreate(BaseModel):
    """发起换票。合同已明示两种保障边界，观众发起时须明确接受（accept_terms）。"""

    ticket_code: str
    mode: str = Field(pattern="^(hold|credit)$")  # hold 保留原票等待 / credit 先转可退信用
    accept_terms: bool = False
    idempotency_key: str | None = None
    # hold 路线必填：目标场次与目标座位（先临占新座）
    target_performance_id: int | None = None
    target_seat_id: int | None = None


class ExchangePurchase(BaseModel):
    """credit 路线：用可退信用购买新座（按普通票原子留座 + 受理支付）。"""

    target_performance_id: int
    target_seat_id: int


class RefundProcess(BaseModel):
    simulate_fail: bool = False  # 演示退款渠道失败；failed 后可重试
