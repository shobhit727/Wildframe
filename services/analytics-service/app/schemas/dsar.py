"""Analytics-service DSAR schemas."""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


# Response shape for a DSAR export: the stored export record with its JSON data as text.
class AnalyticsExportResponse(BaseModel):
    id: UUID
    user_id: UUID
    dsar_id: UUID
    export_format: str
    retention_days: int
    sla_compliant: bool
    data: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)
