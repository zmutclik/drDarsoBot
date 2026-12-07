from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, String, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class RiwayatBerkas(Base):
    """Simpan/pulihkan prompts/system.md & kb/info_rs.md dari web. Isi berkas tetap di file (dibaca bot);
    tabel ini mencatat siapa & kapan, serta nama file cadangan isi SEBELUM perubahan (*.YYYYMMDD-HHMMSS.bak)."""

    __tablename__ = "riwayat_berkas"
    __table_args__ = (Index("ix_riwayat_berkas", "berkas", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    berkas: Mapped[str] = mapped_column(String(20))              # system | info_rs
    aksi: Mapped[str] = mapped_column(String(10))                # simpan | pulihkan
    cadangan: Mapped[str | None] = mapped_column(String(100))    # nama file .bak (isi sebelum aksi)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
