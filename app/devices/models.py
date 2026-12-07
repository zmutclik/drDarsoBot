from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class DeviceEvent(Base):
    """Riwayat koneksi perangkat WhatsApp (drDarsoBot_context.md §8), append-only. Dicatat saat pengguna
    menghubungkan/memutuskan dari web, dan oleh maintenance worker yang memantau status GOWA."""

    __tablename__ = "device_events"
    __table_args__ = (Index("ix_device_events_device", "device_id", "id"),
                      Index("ix_device_events_waktu", "event", "created_at"))

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(100))
    event: Mapped[str] = mapped_column(String(10))               # terhubung | terputus
    keterangan: Mapped[str] = mapped_column(String(255), default="")
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
