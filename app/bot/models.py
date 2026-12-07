from datetime import datetime

from sqlalchemy import JSON, BigInteger, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

TEKS_MAX_LENGTH = 4000


class MessageLog(Base):
    """Log evaluasi bot, append-only (drDarsoBot_context.md §8). Satu baris = satu jawaban bot.

    Nomor WA hanya disimpan sebagai HMAC (§11). device_id "simulasi" = dari menu Coba Bot.
    """

    __tablename__ = "message_log"
    __table_args__ = (
        Index("ix_message_log_waktu", "created_at"),
        Index("ix_message_log_device_waktu", "device_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    device_id: Mapped[str] = mapped_column(String(100))
    nomor_wa_hash: Mapped[str] = mapped_column(String(64))
    # Baris percakapan balasan bot (untuk chip tool di Live Chats). Tanpa FK: log tidak ikut terhapus/terkunci.
    percakapan_id: Mapped[int | None] = mapped_column(BigInteger, index=True)
    pesan: Mapped[str] = mapped_column(Text)
    jawaban: Mapped[str] = mapped_column(Text)
    model: Mapped[str] = mapped_column(String(100))
    tools: Mapped[list] = mapped_column(JSON)                   # [{"nama": ..., "argumen": {...}}]
    darurat: Mapped[bool] = mapped_column(default=False)        # dijawab filter darurat, tanpa LLM
    tokens: Mapped[int] = mapped_column(default=0)
    latency_ms: Mapped[int] = mapped_column(default=0)
    status: Mapped[str] = mapped_column(String(10))             # ok | cache | error
    sumber_error: Mapped[str | None] = mapped_column(String(10))   # llm | simrs
    detail_json: Mapped[dict] = mapped_column(JSON)             # langkah proses (inspektur Coba Bot)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
