from typing import Annotated, Optional

from pydantic import BaseModel, ConfigDict, StringConstraints


class BookRevisit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    forecast: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    proof_visit: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    photo_receipt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    team_member: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ReleaseKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handoff: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    key_tag: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class ReturnKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handoff: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
    receipt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class CancelBooking(BaseModel):
    model_config = ConfigDict(extra="forbid")
    handoff: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]


class SetQuota(BaseModel):
    # The service accepts the neighboring date/limit vocabulary as well;
    # extra fields are preserved so API aliases do not need duplicate schemas.
    model_config = ConfigDict(extra="allow")

    code: Optional[str] = None
    day: Optional[str] = None
    quota: Optional[int] = None
    expected_version: Optional[int] = None


class ScheduleDay(SetQuota):
    """Semantic alias for callers that name the operation schedule-day."""
