from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

DETAIL_MAX_LENGTH = 500


class ActivityLog(Base):
    """Jejak aksi pengguna admin console, append-only (drDarsoBot_context.md §8): login, takeover, tandai dicek,
    simpan/pulihkan prompt & KB, perangkat, kelola user. Tidak bisa diubah/dihapus dari web."""

    __tablename__ = "activity_log"
    __table_args__ = (Index("ix_activity_log_waktu", "created_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    aksi: Mapped[str] = mapped_column(String(40))
    detail: Mapped[str] = mapped_column(String(DETAIL_MAX_LENGTH), default="")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
