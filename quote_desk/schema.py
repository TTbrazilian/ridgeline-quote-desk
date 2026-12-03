"""Output schema for parsed RFQs."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Unit = Literal["EA", "BX", "CS", "PK", "PR"]
MatchMethod = Literal["ridgeline_part_number", "cross_reference", "description", "llm"]


class Line(BaseModel):
    model_config = ConfigDict(extra="forbid")

    line: int
    as_written: str
    quantity: int | None = None
    unit: Unit | None = None
    ridgeline_part_number: str | None = None
    match_method: MatchMethod | None = None
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    needs_review: bool = False
    flags: list[str] = Field(default_factory=list)
    note: str | None = None


class RFQ(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rfq_id: str
    customer_id: str | None = None
    customer_name: str | None = None
    lines: list[Line] = Field(default_factory=list)
    non_item_rows: list[str] = Field(default_factory=list)
