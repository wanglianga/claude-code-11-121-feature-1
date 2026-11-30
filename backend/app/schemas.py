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
