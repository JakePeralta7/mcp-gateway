from datetime import datetime
from typing import Any

from sqlalchemy import DateTime, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {
        dict[str, Any]: JSONB,
        list: JSONB,
    }


class TimestampMixin:
    """created_at/updated_at columns (timestamptz, server-side now()).

    Metadata-only shared definition: the mapped columns are identical to
    the hand-written pair this replaced (same type, server_default and
    onupdate), so applying the mixin changes no DDL and needs no Alembic
    revision. Models that carry only one of the columns, or a hand-defined
    variant with different defaults, keep their explicit columns.
    """

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
