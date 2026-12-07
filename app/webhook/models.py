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
        # Riwayat per percakapan (bot & Live Chats)
        Index("ix_percakapan_device_nomor", "device_id", "nomor_wa", "id"),
        # Dashboard & menu Perangkat: hitung pesan per rentang waktu
        Index("ix_percakapan_waktu", "created_at", "arah"),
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


class Takeover(Base):
    """Operator mengambil alih percakapan (device_id, nomor_wa): bot berhenti membalas (kecuali filter darurat).

    Aktif = `aktif` 1 dan aktivitas operator terakhir masih dalam TAKEOVER_TIMEOUT_MENIT. `aktif` bernilai NULL
    saat selesai, sehingga UNIQUE (device_id, nomor_wa, aktif) menjamin maks. satu takeover aktif per percakapan
    (MariaDB tidak punya partial unique index; NULL boleh berulang).
    """

    __tablename__ = "takeover"
    __table_args__ = (UniqueConstraint("device_id", "nomor_wa", "aktif", name="uq_takeover_aktif"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(100))
    nomor_wa: Mapped[str] = mapped_column(String(32))
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    aktif: Mapped[bool | None] = mapped_column(default=True)
    mulai: Mapped[datetime] = mapped_column(server_default=func.now())
    aktivitas_terakhir: Mapped[datetime] = mapped_column(server_default=func.now())   # dasar lepas otomatis
    selesai: Mapped[datetime | None]
    selesai_oleh: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))  # NULL = otomatis


class Perhatian(Base):
    """Kelompok "Perlu perhatian" di Live Chats. Selesai saat diambil alih atau ditandai sudah dicek."""

    __tablename__ = "perhatian"
    __table_args__ = (Index("ix_perhatian_percakapan", "device_id", "nomor_wa", "dicek_at"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(100))
    nomor_wa: Mapped[str] = mapped_column(String(32))
    jenis: Mapped[str] = mapped_column(String(10))                   # darurat | bot_gagal
    keterangan: Mapped[str] = mapped_column(String(255), default="")
    message_log_id: Mapped[int | None] = mapped_column(BigInteger)
    dicek_oleh: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    dicek_at: Mapped[datetime | None] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
