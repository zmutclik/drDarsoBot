import asyncio
import contextlib
import logging

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.bot import service as bot
from app.core.config import settings
from app.integrations import gowa
from app.jobs.queue import task
from app.webhook.models import Percakapan
from app.webhook.service import TASK_BALAS

log = logging.getLogger(__name__)

INTERVAL_MENGETIK = 10           # detik; WhatsApp menghapus indikator ±25 detik setelah `start` terakhir


async def _mengetik(ctx: dict, masuk: Percakapan, aktif: bool) -> None:
    """Best-effort: gagal menampilkan indikator tidak boleh menggagalkan balasan."""
    try:
        await gowa.set_mengetik(
            ctx["http"], base_url=settings.GOWA_BASE_URL, basic_auth=settings.GOWA_BASIC_AUTH,
            device_id=masuk.device_id, tujuan=masuk.jid, aktif=aktif, timeout=settings.GOWA_TIMEOUT,
        )
    except gowa.GowaError as err:
        log.info("indikator_mengetik_gagal", extra={"alasan": str(err)})


async def _perbarui_mengetik(ctx: dict, masuk: Percakapan) -> None:
    while True:
        await asyncio.sleep(INTERVAL_MENGETIK)
        await _mengetik(ctx, masuk, True)


@task(TASK_BALAS)
async def balas_pesan(ctx: dict, percakapan_id: int) -> None:
    # 1. Baca (read-only, tanpa transaksi tulis). Idempotent: pesan yang sudah dibalas tidak diproses ulang.
    async with ctx["db"]() as db:
        masuk = await db.get(Percakapan, percakapan_id)
        sudah_dibalas = await db.scalar(
            select(Percakapan.id).where(Percakapan.balasan_untuk_id == percakapan_id)
        )
        if masuk is None or sudah_dibalas is not None:
            return
        # Riwayat untuk pertanyaan lanjutan: N pesan terakhir nomor ini di perangkat yang sama, sebelum pesan ini
        sebelumnya = list(await db.scalars(
            select(Percakapan)
            .where(Percakapan.device_id == masuk.device_id, Percakapan.nomor_wa == masuk.nomor_wa,
                   Percakapan.id < masuk.id)
            .order_by(Percakapan.id.desc()).limit(settings.RIWAYAT_N_PESAN)
        ))
    riwayat = [("user" if p.arah == "masuk" else "assistant", p.pesan) for p in reversed(sebelumnya)]

    # TODO tahap 3: percakapan yang sedang di-takeover tidak dibalas bot (setelah filter darurat, §5).

    # 2. Susun jawaban (LLM/SIMRS) lalu kirim ke GOWA, semuanya di luar transaksi. LLM/SIMRS gagal tidak
    #    melempar (pesan cadangan); GOWA gagal → exception → worker me-retry (jawaban disusun ulang).
    #    Selama menyusun jawaban, pasien melihat "sedang mengetik…" (diperbarui tiap INTERVAL_MENGETIK detik).
    await _mengetik(ctx, masuk, True)
    perbarui = asyncio.create_task(_perbarui_mengetik(ctx, masuk))
    try:
        jawaban = await bot.jawab(ctx["http"], masuk.pesan, riwayat)
    finally:
        perbarui.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await perbarui
    try:
        wa_message_id = await gowa.kirim_teks(
            ctx["http"], base_url=settings.GOWA_BASE_URL, basic_auth=settings.GOWA_BASIC_AUTH,
            device_id=masuk.device_id, tujuan=masuk.jid, pesan=jawaban.teks, timeout=settings.GOWA_TIMEOUT,
        )
    except gowa.GowaError:
        await _mengetik(ctx, masuk, False)     # pesan terkirim menghapus indikator sendiri; gagal kirim tidak
        raise

    # 3. Catat pesan keluar + message_log. Bila retry setelah kirim sukses tapi catat gagal, UNIQUE
    #    balasan_untuk_id mencegah baris ganda (WhatsApp mungkin menerima dua kali: at-least-once).
    try:
        async with ctx["db"]() as db, db.begin():
            keluar = Percakapan(
                device_id=masuk.device_id, nomor_wa=masuk.nomor_wa, jid=masuk.jid, pesan=jawaban.teks,
                arah="keluar", pengirim="bot", wa_message_id=wa_message_id, balasan_untuk_id=masuk.id,
            )
            db.add(keluar)
            await db.flush()
            db.add(bot.buat_log(jawaban, device_id=masuk.device_id, nomor_wa=masuk.nomor_wa, pesan=masuk.pesan,
                                percakapan_id=keluar.id))
    except IntegrityError:
        log.info("balasan_sudah_tercatat", extra={"percakapan_id": percakapan_id})
