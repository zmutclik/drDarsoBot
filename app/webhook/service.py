import logging
from enum import StrEnum

from pydantic import ValidationError
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import db_now_plus
from app.jobs.queue import enqueue
from app.webhook.models import PESAN_MAX_LENGTH, Percakapan, Takeover
from app.webhook.schemas import PesanMasuk, PesanPayload, WebhookEnvelope

log = logging.getLogger(__name__)

TASK_BALAS = "webhook.balas_pesan"
CHAT_BUKAN_PRIBADI = ("@g.us", "@broadcast", "@newsletter")   # grup, status, saluran: tidak dilayani


def takeover_aktif():
    """Kondisi takeover yang masih berlaku: belum dikembalikan dan operator aktif dalam TAKEOVER_TIMEOUT_MENIT.
    Takeover yang lewat batas dianggap selesai saat itu juga; maintenance `tutup_takeover_kedaluwarsa`
    hanya merapikan barisnya."""
    return and_(Takeover.aktif.is_(True),
                Takeover.aktivitas_terakhir > db_now_plus(-settings.TAKEOVER_TIMEOUT_MENIT * 60))


class Hasil(StrEnum):
    DISIMPAN = "disimpan"
    DIABAIKAN = "diabaikan"
    DUPLIKAT = "duplikat"
    DIBLOKIR = "diblokir"
    RATE_LIMIT = "rate_limit"


def pesan_dari_webhook(envelope: WebhookEnvelope) -> PesanMasuk | None:
    """Ambil pesan teks pribadi dari pasien; event lain, pesan sendiri, grup, dan non-teks → None."""
    if envelope.event != "message":
        return None
    try:
        p = PesanPayload.model_validate(envelope.payload)
    except ValidationError:
        return None
    jid = p.from_
    if p.is_from_me or not jid or any(x in (p.chat_id or jid) for x in CHAT_BUKAN_PRIBADI):
        return None
    pesan = p.body.strip()
    # Slot ID (session_id) dipakai GOWA sebagai X-Device-Id; JID perangkat bila slot tidak dikirim
    device_id = envelope.session_id or envelope.device_id
    if not pesan or not device_id:
        return None
    nomor = jid.split("@", 1)[0].split(":", 1)[0]          # 628xx:12@s.whatsapp.net → 628xx
    return PesanMasuk(
        device_id=device_id, wa_message_id=p.id, nomor_wa=nomor[:32], jid=jid,
        pesan=pesan[:PESAN_MAX_LENGTH],
    )


async def terima_pesan(db: AsyncSession, pesan: PesanMasuk) -> Hasil:
    """Simpan pesan masuk + job balasan dalam satu transaksi (outbox): job hanya ada bila pesan tersimpan."""
    if pesan.nomor_wa in settings.blocked_numbers:
        return Hasil.DIBLOKIR
    try:
        async with db.begin():
            sudah_ada = await db.scalar(select(Percakapan.id).where(
                Percakapan.device_id == pesan.device_id, Percakapan.wa_message_id == pesan.wa_message_id,
            ))
            if sudah_ada is not None:
                return Hasil.DUPLIKAT
            jumlah_semenit = await db.scalar(select(func.count()).select_from(Percakapan).where(
                Percakapan.nomor_wa == pesan.nomor_wa, Percakapan.arah == "masuk",
                Percakapan.created_at > db_now_plus(-60),
            ))
            if jumlah_semenit >= settings.RATE_LIMIT_PER_MENIT:
                log.warning("rate_limit_wa", extra={"device_id": pesan.device_id})
                return Hasil.RATE_LIMIT
            row = Percakapan(
                device_id=pesan.device_id, nomor_wa=pesan.nomor_wa, jid=pesan.jid, pesan=pesan.pesan,
                arah="masuk", pengirim="pasien", wa_message_id=pesan.wa_message_id,
            )
            db.add(row)
            await db.flush()
            enqueue(db, TASK_BALAS, percakapan_id=row.id)
    except IntegrityError:
        # Webhook kembar yang tiba bersamaan: yang kalah balapan menabrak uq_percakapan_wa_message
        return Hasil.DUPLIKAT
    return Hasil.DISIMPAN
