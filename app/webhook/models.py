from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

PESAN_MAX_LENGTH = 4000          # isi pesan dipotong sebelum INSERT (TEXT = 64 KiB, utf8mb4 ≤ 4 byte/karakter)


class Percakapan(Base):
    """Riwayat chat semua perangkat (drDarsoBot_context.md §8). Satu baris = satu pesan masuk atau keluar."""

    __tablename__ = "percakapan"
    __table_args__ = (
        # Dedup webhook: GOWA bisa mengirim ulang pesan yang sama. NULL boleh berulang (pesan tanpa ID).
        UniqueConstraint("device_id", "wa_message_id", name="uq_percakapan_wa_message"),
        # Rate limit per nomor (hitung pesan masuk 1 menit terakhir)
        Index("ix_percakapan_nomor_waktu", "nomor_wa", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(100))         # perangkat GOWA penerima/pengirim
    nomor_wa: Mapped[str] = mapped_column(String(32))           # bagian user dari JID, mis. 6281234567890
    jid: Mapped[str] = mapped_column(String(100))               # tujuan balasan, mis. 6281234567890@s.whatsapp.net
    pesan: Mapped[str] = mapped_column(Text)
    arah: Mapped[str] = mapped_column(String(6))                # masuk | keluar
    pengirim: Mapped[str] = mapped_column(String(10))           # pasien | bot | operator
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))   # operator
    wa_message_id: Mapped[str | None] = mapped_column(String(64))
    # Pesan keluar: pesan masuk yang dibalas. UNIQUE = satu balasan bot per pesan masuk (job aman di-retry).
    balasan_untuk_id: Mapped[int | None] = mapped_column(
        ForeignKey("percakapan.id", ondelete="CASCADE"), unique=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
