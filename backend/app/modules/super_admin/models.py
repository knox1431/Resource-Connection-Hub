from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin


class PlatformIncident(TimestampMixin, Base):
    """The platform review state of a tenant dead-letter event."""

    __tablename__ = "platform_incidents"

    event_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("sync_events.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="open")
    snoozed_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
