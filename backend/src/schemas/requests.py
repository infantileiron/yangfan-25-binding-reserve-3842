from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, StringConstraints
from typing import Annotated

from src.constants.workflow import Decision

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Login(Request):
    email: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    password: Annotated[str, StringConstraints(min_length=1, max_length=200)]


class Import(Request):
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]


class RunRequest(Request):
    dataset_id: Annotated[str, StringConstraints(min_length=36, max_length=36)]
    label: Name
    parameter: FiniteFloat


class ReviewRequest(Request):
    decision: Decision
    samples: Annotated[list[Annotated[str, StringConstraints(min_length=1, max_length=120)]], Field(max_length=500)]
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=1000)]


class ReceiptLineIn(Request):
    sample_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    station: Annotated[str | None, StringConstraints(strip_whitespace=True, max_length=40)] = None
    books: int | None = Field(default=None, ge=1, le=150)
    spine_damage: float | None = Field(default=None, ge=0, le=1)
    volunteer_hours: int | None = Field(default=None, ge=0, le=60)
    cost: float | None = Field(default=None, ge=0, le=10000)


class ReceiptPost(Request):
    receipt_no: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    station: Annotated[str | None, StringConstraints(strip_whitespace=True, max_length=40)] = None
    face_amount: float = Field(ge=0, le=1_000_000)
    lines: Annotated[list[ReceiptLineIn], Field(min_length=1, max_length=500)]


class ReceiptImport(Request):
    name: Name
    csv: Annotated[str, StringConstraints(min_length=1, max_length=1_000_000)]


class ReceiptAction(Request):
    note: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)] = ""
