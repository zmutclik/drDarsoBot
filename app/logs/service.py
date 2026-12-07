from sqlalchemy.ext.asyncio import AsyncSession

from app.logs.models import DETAIL_MAX_LENGTH, ActivityLog


def catat(db: AsyncSession, user_id: int | None, aksi: str, detail: str = "") -> None:
    """Tambah baris activity_log di transaksi pemanggil (ikut commit/rollback bersama aksinya)."""
    db.add(ActivityLog(user_id=user_id, aksi=aksi[:40], detail=detail[:DETAIL_MAX_LENGTH]))
