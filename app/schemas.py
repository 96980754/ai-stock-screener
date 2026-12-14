from __future__ import annotations

import datetime as dt
from typing import Literal
from pydantic import BaseModel, Field


class FavoriteUpsertRequest(BaseModel):
    note: str | None = None
    source_tag: str | None = None
    added_date: dt.date | None = None


class FavoriteToggleRequest(BaseModel):
    source_tag: str | None = None
    added_date: dt.date | None = None
    note: str | None = None


class JournalCreateRequest(BaseModel):
    symbol: str
    plan_date: dt.date
    plan_type: Literal["BUY_PLAN", "WATCH", "REVIEW"] = "BUY_PLAN"
    entry_price: float | None = Field(default=None, gt=0)
    stop_loss_price: float | None = Field(default=None, gt=0)
    target_price: float | None = Field(default=None, gt=0)
    thesis: str | None = None
    review_note: str | None = None


class JournalUpdateRequest(BaseModel):
    plan_type: Literal["BUY_PLAN", "WATCH", "REVIEW"] | None = None
    entry_price: float | None = Field(default=None, gt=0)
    stop_loss_price: float | None = Field(default=None, gt=0)
    target_price: float | None = Field(default=None, gt=0)
    thesis: str | None = None
    review_note: str | None = None
    status: Literal["PLANNED", "EXECUTED", "CANCELLED", "CLOSED"] | None = None


class EtlTriggerRequest(BaseModel):
    trade_date: dt.date | None = None
    stages: list[Literal["STAGE_A", "STAGE_B", "STAGE_C", "FUNNEL"]] | None = None
    bypass_calendar_gate: bool = True
