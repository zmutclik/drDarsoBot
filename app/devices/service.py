"""Perangkat (drDarsoBot_context.md §7 menu 4): nomor WhatsApp yang terpasang di GOWA, status, QR untuk
menghubungkan, riwayat koneksi (device_events), dan memutuskan perangkat.

Sumber kebenaran daftar & status perangkat = GOWA (GET /devices). Label tampilan dari DEVICE_LABELS (.env),
bukan dari web (§2: tidak ada pengaturan per nomor lewat web).
"""
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, nama_tampil
from app.core.config import settings
from app.core.database import db_now_plus
from app.core.format import label_perangkat
from app.devices.models import DeviceEvent
from app.integrations import gowa
from app.integrations.gowa import GowaError
from app.logs.service import catat
from app.webhook.models import Percakapan

RE_DEVICE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")
RE_QR = re.compile(r"^scan-qr-[A-Za-z0-9-]{8,64}\.png$")
MAKS_RIWAYAT = 20


class TidakValid(Exception):
    pass


class SudahTerhubung(Exception):
    pass


@dataclass(frozen=True)
class Perangkat:
    id: str
    label: str
    nomor: str                 # bagian user JID; kosong bila belum pernah login
    state: str                 # dari GOWA: logged_in | disconnected | ...
    nama_wa: str

    @property
    def terhubung(self) -> bool:
        return self.state == "logged_in"


def _gowa(**extra) -> dict:
    return {"base_url": settings.GOWA_BASE_URL, "basic_auth": settings.GOWA_BASIC_AUTH,
            "timeout": settings.GOWA_TIMEOUT, **extra}


def _perangkat(d: dict) -> Perangkat:
    jid = str(d.get("jid") or "")
    return Perangkat(id=str(d["id"]), label=label_perangkat(str(d["id"])),
                     nomor=jid.split("@", 1)[0].split(":", 1)[0], state=str(d.get("state") or ""),
                     nama_wa=str(d.get("display_name") or ""))


async def daftar(http: httpx.AsyncClient) -> list[Perangkat]:
    """GowaError diteruskan ke pemanggil (halaman menampilkan peringatan)."""
    return [_perangkat(d) for d in await gowa.daftar_perangkat(http, **_gowa())]


async def catat_bila_berubah(db: AsyncSession, device_id: str, event: str, keterangan: str,
                             user_id: int | None = None) -> bool:
    """Di transaksi pemanggil: tambah device_events hanya bila berbeda dari event terakhir perangkat itu."""
    terakhir = await db.scalar(select(DeviceEvent.event).where(DeviceEvent.device_id == device_id)
                               .order_by(DeviceEvent.id.desc()).limit(1).with_for_update())
    if terakhir == event:
        return False
    db.add(DeviceEvent(device_id=device_id[:100], event=event, keterangan=keterangan[:255], user_id=user_id))
    return True


@dataclass
class Statistik:
    pesan_hari_ini: int
    pesan_terakhir: datetime | None
    terputus_7_hari: int
    riwayat: list[tuple[DeviceEvent, str | None]]


def _awal_hari_ini_utc() -> datetime:
    tz = ZoneInfo(settings.DISPLAY_TIMEZONE)
    lokal = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    return lokal.astimezone(UTC).replace(tzinfo=None)


async def statistik(db: AsyncSession, device_id: str) -> Statistik:
    hari_ini, terakhir = (await db.execute(
        # MariaDB tidak mengenal COUNT(*) FILTER (...): pakai SUM(kondisi)
        select(func.coalesce(func.sum(case((Percakapan.created_at >= _awal_hari_ini_utc(), 1), else_=0)), 0),
               func.max(Percakapan.created_at))
        .where(Percakapan.device_id == device_id, Percakapan.arah == "masuk")
    )).one()
    terputus = await db.scalar(select(func.count()).select_from(DeviceEvent).where(
        DeviceEvent.device_id == device_id, DeviceEvent.event == "terputus",
        DeviceEvent.created_at > db_now_plus(-7 * 86400)))
    riwayat = list(await db.execute(
        select(DeviceEvent, nama_tampil()).outerjoin(User, User.id == DeviceEvent.user_id)
        .where(DeviceEvent.device_id == device_id).order_by(DeviceEvent.id.desc()).limit(MAKS_RIWAYAT)))
    return Statistik(pesan_hari_ini=int(hari_ini or 0), pesan_terakhir=terakhir, terputus_7_hari=terputus or 0,
                     riwayat=[(e, nama) for e, nama in riwayat])


async def tambah(db: AsyncSession, http: httpx.AsyncClient, user_id: int, device_id: str) -> None:
    device_id = device_id.strip()
    if not RE_DEVICE_ID.match(device_id):
        raise TidakValid("ID perangkat 2–40 karakter: huruf kecil, angka, - atau _, diawali huruf/angka.")
    if any(p.id == device_id for p in await daftar(http)):
        raise TidakValid(f"Perangkat \"{device_id}\" sudah ada.")
    await gowa.tambah_perangkat(http, **_gowa(device_id=device_id))
    async with db.begin():
        catat(db, user_id, "tambah_perangkat", device_id)


async def minta_qr(http: httpx.AsyncClient, device_id: str) -> tuple[str, int]:
    try:
        return await gowa.minta_qr(http, **_gowa(device_id=device_id))
    except GowaError as err:
        if err.kode == "ALREADY_LOGGED_IN":
            raise SudahTerhubung from None
        raise


MASA_KODE = 160            # detik; kode pairing WhatsApp berlaku ±2–3 menit


def normalisasi_nomor(nomor: str) -> str:
    """0812-3456-7890 / +62 812… → 6281234567890. Kosong bila bukan nomor yang wajar."""
    angka = "".join(c for c in nomor if c.isdigit())
    if angka.startswith("0"):
        angka = "62" + angka[1:]
    return angka if 10 <= len(angka) <= 15 else ""


async def minta_kode(http: httpx.AsyncClient, device_id: str, nomor: str) -> str:
    """Kode pairing berformat ABCD-EFGH."""
    nomor = normalisasi_nomor(nomor)
    if not nomor:
        raise TidakValid("Nomor WhatsApp tidak valid. Contoh: 0812-3456-7890.")
    try:
        kode = await gowa.minta_kode(http, **_gowa(device_id=device_id, nomor=nomor))
    except GowaError as err:
        if err.kode == "ALREADY_LOGGED_IN":
            raise SudahTerhubung from None
        raise
    kode = kode.replace("-", "").upper()
    return f"{kode[:4]}-{kode[4:]}" if len(kode) == 8 else kode


async def cek_login(db: AsyncSession, http: httpx.AsyncClient, user_id: int, device_id: str,
                    cara: str = "QR dipindai dari web") -> bool:
    """Dipanggil berulang selama QR tampil. True (dan dicatat atas nama pengguna) bila sudah terhubung."""
    p = next((p for p in await daftar(http) if p.id == device_id), None)
    if p is None or not p.terhubung:
        return False
    async with db.begin():
        if await catat_bila_berubah(db, device_id, "terhubung", cara, user_id):
            catat(db, user_id, "hubungkan_perangkat", f"{label_perangkat(device_id)} · {device_id}")
    return True


async def putuskan(db: AsyncSession, http: httpx.AsyncClient, user_id: int, device_id: str) -> None:
    await gowa.logout_perangkat(http, **_gowa(device_id=device_id))
    async with db.begin():
        db.add(DeviceEvent(device_id=device_id[:100], event="terputus", keterangan="Diputuskan dari web",
                           user_id=user_id))
        catat(db, user_id, "putuskan_perangkat", f"{label_perangkat(device_id)} · {device_id}")


def qr_valid(nama: str) -> bool:
    return bool(RE_QR.match(nama))


async def ambil_qr(http: httpx.AsyncClient, nama: str) -> bytes:
    return await gowa.ambil_qr(http, **_gowa(nama=nama))


def kedaluwarsa(detik: int) -> int:
    """Epoch (detik) saat QR berakhir; dibawa di URL polling."""
    return int((datetime.now(UTC) + timedelta(seconds=detik)).timestamp())
