import asyncio
import contextlib
import logging

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from app.bot import darurat
from app.bot import service as bot
from app.core.config import settings
from app.integrations import gowa
from app.core.database import db_now_plus, db_time_plus
from app.jobs.queue import maintenance, task
from app.webhook.models import Percakapan, Perhatian, Takeover
from app.webhook.service import TASK_BALAS, takeover_aktif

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
        diambil_alih = await db.scalar(select(Takeover.id).where(
            Takeover.device_id == masuk.device_id, Takeover.nomor_wa == masuk.nomor_wa, takeover_aktif()))
    riwayat = [("user" if p.arah == "masuk" else "assistant", p.pesan) for p in reversed(sebelumnya)]

    # Sedang diambil alih operator: bot diam, kecuali pesan darurat (template IGD tetap dikirim, §5)
    if diambil_alih is not None and not darurat.cari_kata_kunci(masuk.pesan):
        return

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
            log_bot = bot.buat_log(jawaban, device_id=masuk.device_id, nomor_wa=masuk.nomor_wa, pesan=masuk.pesan,
                                   percakapan_id=keluar.id)
            db.add(log_bot)
            await db.flush()
            perhatian = _perhatian(jawaban)
            if perhatian and diambil_alih is None:      # sedang diambil alih: operator sudah menangani
                jenis, keterangan = perhatian
                db.add(Perhatian(device_id=masuk.device_id, nomor_wa=masuk.nomor_wa, jenis=jenis,
                                 keterangan=keterangan, message_log_id=log_bot.id))
    except IntegrityError:
        log.info("balasan_sudah_tercatat", extra={"percakapan_id": percakapan_id})


def _perhatian(j: bot.Jawaban) -> tuple[str, str] | None:
    """(jenis, keterangan) untuk kelompok "Perlu perhatian" di Live Chats."""
    if j.darurat:
        return "darurat", f'Kata kunci: "{j.kata_kunci}" · template IGD terkirim'
    if j.status == "error":
        return "bot_gagal", "SIMRS gagal, pasien diarahkan ke loket/admisi" if j.sumber_error == "simrs" \
            else "LLM gagal, pesan cadangan terkirim"
    return None


@maintenance
async def tutup_takeover_kedaluwarsa(ctx: dict) -> None:
    """Takeover tanpa aktivitas operator selama TAKEOVER_TIMEOUT_MENIT ditutup (selesai_oleh NULL = otomatis)."""
    batas = settings.TAKEOVER_TIMEOUT_MENIT * 60
    async with ctx["db"]() as db, db.begin():
        await db.execute(
            update(Takeover)
            .where(Takeover.aktif.is_(True), Takeover.aktivitas_terakhir <= db_now_plus(-batas))
            .values(aktif=None, selesai=db_time_plus(Takeover.aktivitas_terakhir, batas))
        )
