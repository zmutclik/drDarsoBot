from sqlalchemy import delete

from app.bot.models import MessageLog
from app.core.config import settings
from app.core.database import db_now_plus, delete_in_batches
from app.jobs.queue import maintenance
from app.logs.models import ActivityLog


@maintenance
async def hapus_log_lama(ctx: dict) -> None:
    """Retensi message_log & activity_log (drDarsoBot_context.md §8). LOG_RETENSI_HARI=0: simpan selamanya."""
    if settings.LOG_RETENSI_HARI <= 0:
        return
    batas = db_now_plus(-settings.LOG_RETENSI_HARI * 86400)
    await delete_in_batches(ctx["db"], delete(MessageLog).where(MessageLog.created_at < batas))
    await delete_in_batches(ctx["db"], delete(ActivityLog).where(ActivityLog.created_at < batas))
