"""Coba Bot (drDarsoBot_context.md §7 menu 3): chat simulasi dengan alur bot yang sama, tanpa kirim WhatsApp.

Tiap sesi simulasi = "nomor" `simulasi:<user_id>:<sesi>`; riwayatnya dibaca dari message_log
(device_id "simulasi", nomor di-HMAC seperti pesan asli), jadi tidak butuh tabel tambahan.
"""
import re
import secrets
from pathlib import Path

import httpx
import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.bot import service as bot
from app.bot.models import MessageLog
from app.core.config import settings
from app.logs.service import catat

DEVICE_SIMULASI = "simulasi"
MAKS_PESAN = 50
RE_SESI = re.compile(r"^[a-z0-9]{16}$")


class TidakDitemukan(Exception):
    pass


def sesi_baru() -> str:
    return secrets.token_hex(8)


def sesi_valid(sesi: str) -> bool:
    return bool(RE_SESI.match(sesi))


def _nomor(user_id: int, sesi: str) -> str:
    return f"simulasi:{user_id}:{sesi}"


def _milik(user_id: int, sesi: str):
    return (MessageLog.device_id == DEVICE_SIMULASI) & (MessageLog.nomor_wa_hash == bot.hash_nomor(_nomor(user_id, sesi)))


async def riwayat(db: AsyncSession, user_id: int, sesi: str, sebelum_id: int | None = None) -> list[MessageLog]:
    q = select(MessageLog).where(_milik(user_id, sesi))
    if sebelum_id is not None:
        q = q.where(MessageLog.id < sebelum_id)
    return list(await db.scalars(q.order_by(MessageLog.id.desc()).limit(MAKS_PESAN)))[::-1]


def _untuk_llm(logs: list[MessageLog]) -> list[tuple[str, str]]:
    pasangan = [x for log in logs for x in (("user", log.pesan), ("assistant", log.jawaban))]
    return pasangan[-settings.RIWAYAT_N_PESAN:] if settings.RIWAYAT_N_PESAN > 0 else []


async def kirim(db: AsyncSession, http: httpx.AsyncClient, user_id: int, sesi: str, pesan: str) -> MessageLog:
    # 1. Riwayat (read-only), 2. alur bot di luar transaksi (LLM/SIMRS), 3. catat di message_log
    async with db.begin():
        logs = await riwayat(db, user_id, sesi)
    jawaban = await bot.jawab(http, pesan, _untuk_llm(logs))
    async with db.begin():
        log = bot.buat_log(jawaban, device_id=DEVICE_SIMULASI, nomor_wa=_nomor(user_id, sesi), pesan=pesan,
                           percakapan_id=None)
        db.add(log)
        await db.flush()
        await db.refresh(log)
    return log


async def ambil(db: AsyncSession, log_id: int) -> MessageLog:
    log = await db.get(MessageLog, log_id)
    if log is None or log.device_id != DEVICE_SIMULASI:
        raise TidakDitemukan
    return log


def _slug(teks: str) -> str:
    kata = re.sub(r"[^a-z0-9]+", "-", teks.casefold()).strip("-")
    return "-".join(kata.split("-")[:5]) or "kasus"


async def jadikan_kasus_uji(db: AsyncSession, user_id: int, log_id: int, sesi: str) -> str:
    """Tambah ke tests/kasus_uji.yaml: pesan, riwayat sebelumnya di sesi yang sama, tool & argumen saat ini
    sebagai yang diharapkan (penguji memeriksa/menyunting file bila jawabannya ternyata salah)."""
    async with db.begin():
        log = await ambil(db, log_id)
        sebelumnya = await riwayat(db, user_id, sesi, sebelum_id=log.id) if sesi_valid(sesi) else []
    path = Path(settings.KASUS_UJI_PATH)
    isi = path.read_text(encoding="utf-8") if path.exists() else ""
    ada = {k.get("id") for k in (yaml.safe_load(isi) or []) if isinstance(k, dict)}
    dasar = kasus_id = _slug(log.pesan)
    n = 2
    while kasus_id in ada:
        kasus_id, n = f"{dasar}-{n}", n + 1
    kasus = {
        "id": kasus_id,
        "pesan": log.pesan,
        "riwayat": [{"role": r, "teks": t} for r, t in _untuk_llm(sebelumnya)],
        "tools_diharapkan": [{"nama": t["nama"], "argumen": t["argumen"]} for t in log.tools],
    }
    if log.darurat:
        kasus["darurat"] = True
    blok = yaml.safe_dump([kasus], allow_unicode=True, sort_keys=False, default_flow_style=None)
    with path.open("a", encoding="utf-8") as f:
        f.write(("" if not isi or isi.endswith("\n") else "\n") + blok)
    async with db.begin():
        catat(db, user_id, "kasus_uji", f"{path.name} · {kasus_id}")
    return kasus_id
