import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.integrations import gowa
from app.jobs.queue import task
from app.webhook.models import Percakapan
from app.webhook.service import BALASAN_SEMENTARA, TASK_BALAS

log = logging.getLogger(__name__)


@task(TASK_BALAS)
async def balas_pesan(ctx: dict, percakapan_id: int) -> None:
    # 1. Baca (transaksi singkat). Idempotent: pesan yang sudah dibalas tidak dikirim ulang.
    async with ctx["db"]() as db:
        masuk = await db.get(Percakapan, percakapan_id)
        sudah_dibalas = await db.scalar(
            select(Percakapan.id).where(Percakapan.balasan_untuk_id == percakapan_id)
        )
    if masuk is None or sudah_dibalas is not None:
        return

    # 2. I/O ke GOWA di luar transaksi; balasan lewat perangkat yang menerima pesan. Gagal → retry worker.
    balasan = BALASAN_SEMENTARA
    wa_message_id = await gowa.kirim_teks(
        ctx["http"], base_url=settings.GOWA_BASE_URL, basic_auth=settings.GOWA_BASIC_AUTH,
        device_id=masuk.device_id, tujuan=masuk.jid, pesan=balasan, timeout=settings.GOWA_TIMEOUT,
    )

    # 3. Catat pesan keluar. Bila retry setelah kirim sukses tapi catat gagal, UNIQUE balasan_untuk_id
    #    mencegah baris ganda (WhatsApp mungkin menerima dua kali: at-least-once).
    try:
        async with ctx["db"]() as db, db.begin():
            db.add(Percakapan(
                device_id=masuk.device_id, nomor_wa=masuk.nomor_wa, jid=masuk.jid, pesan=balasan,
                arah="keluar", pengirim="bot", wa_message_id=wa_message_id, balasan_untuk_id=masuk.id,
            ))
    except IntegrityError:
        log.info("balasan_sudah_tercatat", extra={"percakapan_id": percakapan_id})
