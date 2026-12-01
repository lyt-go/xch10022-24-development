"""控制点领域的 HTTP 请求/响应模型。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class FramePoint(BaseModel):
    point_code: str
    east: float
    north: float
    elevation: float


class HandoverPointIn(BaseModel):
    point_code: str
    version_no: int
    source_doc: str | None = None
    basis_note: str = ""


class HandoverPayload(BaseModel):
    handover_no: str
    title: str
    basis_doc: str
    retroactive: bool = True
    note: str = ""
    points: list[HandoverPointIn] = Field(min_length=1)


class ErrataPayload(BaseModel):
    request_id: str
    point_code: str
    axis: str  # E / N / H
    delta: float
    basis_doc: str
    measured_error: float | None = None


class DrawingPayload(BaseModel):
    title: str
    scale: str
    basis_edition: int
    frame: list[FramePoint] = Field(min_length=1)
    handover_id: int | None = None
    request_id: str | None = None
