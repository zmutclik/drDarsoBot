"""Log (drDarsoBot_context.md §7 menu 5, §8): Log Pesan (message_log) & Log Aktivitas (activity_log), hanya baca.
Penghapusan hanya oleh maintenance retensi (`LOG_RETENSI_HARI`, 0 = tidak pernah)."""
import json
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import Select, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, nama_tampil
from app.bot.models import MessageLog
from app.bot.tools import definisi
from app.core.config import settings
from app.logs.models import DETAIL_MAX_LENGTH, ActivityLog

PER_HALAMAN = 50
STATUS = ("ok", "error", "cache")
TOOL_KHUSUS = {"darurat": "filter darurat", "tanpa": "tanpa tool"}

LABEL_AKSI = {
    "login": "Login", "takeover": "Ambil alih", "kembalikan_ke_bot": "Kembalikan ke bot",
    "tandai_dicek": "Tandai dicek", "simpan_berkas": "Simpan berkas", "pulihkan_berkas": "Pulihkan berkas",
    "kasus_uji": "Jadikan kasus uji", "tambah_perangkat": "Tambah perangkat",
    "hubungkan_perangkat": "Hubungkan perangkat", "putuskan_perangkat": "Putuskan perangkat",
    "tambah_pengguna": "Tambah pengguna", "reset_password": "Reset password",
    "nonaktifkan_pengguna": "Nonaktifkan pengguna", "aktifkan_pengguna": "Aktifkan pengguna",
    "ganti_password": "Ganti password",
}


def catat(db: AsyncSession, user_id: int | None, aksi: str, detail: str = "") -> None:
    """Tambah baris activity_log di transaksi pemanggil (ikut commit/rollback bersama aksinya)."""
    db.add(ActivityLog(user_id=user_id, aksi=aksi[:40], detail=detail[:DETAIL_MAX_LENGTH]))


def nama_tool() -> list[str]:
    return [d["function"]["name"] for d in definisi([])]


@dataclass(frozen=True)
class Filter:
    tanggal: date | None = None
    perangkat: str = ""
    status: str = ""
    tool: str = ""

    def terapkan(self, q: Select) -> Select:
        if self.tanggal:
            tz = ZoneInfo(settings.DISPLAY_TIMEZONE)
            awal = datetime.combine(self.tanggal, time(), tz).astimezone(UTC).replace(tzinfo=None)
            q = q.where(MessageLog.created_at >= awal, MessageLog.created_at < awal + timedelta(days=1))
        if self.perangkat:
            q = q.where(MessageLog.device_id == self.perangkat)
        if self.status in STATUS:
            q = q.where(MessageLog.status == self.status)
        if self.tool == "darurat":
            q = q.where(MessageLog.darurat.is_(True))
        elif self.tool == "tanpa":
            q = q.where(MessageLog.darurat.is_(False), func.json_length(MessageLog.tools) == 0)
        elif self.tool:
            q = q.where(func.json_contains(MessageLog.tools, json.dumps({"nama": self.tool})) == 1)
        return q


@dataclass
class Halaman:
    baris: list
    total: int
    halaman: int

    @property
    def jumlah_halaman(self) -> int:
        return max(1, -(-self.total // PER_HALAMAN))

    @property
    def dari(self) -> int:
        return (self.halaman - 1) * PER_HALAMAN + 1 if self.total else 0

    @property
    def sampai(self) -> int:
        return min(self.total, self.halaman * PER_HALAMAN)

    def nomor_halaman(self) -> list[int | None]:
        """1 … 4 5 [6] 7 8 … 31; None = elipsis."""
        n, h = self.jumlah_halaman, self.halaman
        tampil = sorted({1, n, *range(max(1, h - 2), min(n, h + 2) + 1)})
        hasil: list[int | None] = []
        for i, x in enumerate(tampil):
            if i and x - tampil[i - 1] > 1:
                hasil.append(None)
            hasil.append(x)
        return hasil


def _halaman(halaman: int, total: int) -> int:
    return min(max(1, halaman), max(1, -(-total // PER_HALAMAN)))


async def log_pesan(db: AsyncSession, f: Filter, halaman: int = 1) -> Halaman:
    total = await db.scalar(f.terapkan(select(func.count()).select_from(MessageLog))) or 0
    halaman = _halaman(halaman, total)
    # Kolom detail_json (besar) tidak dibaca untuk tabel
    q = f.terapkan(select(MessageLog.id, MessageLog.created_at, MessageLog.device_id, MessageLog.nomor_wa_hash,
                          MessageLog.pesan, MessageLog.tools, MessageLog.darurat, MessageLog.status,
                          MessageLog.sumber_error, MessageLog.latency_ms))
    baris = list(await db.execute(q.order_by(MessageLog.id.desc())
                                  .limit(PER_HALAMAN).offset((halaman - 1) * PER_HALAMAN)))
    return Halaman(baris=baris, total=total, halaman=halaman)


async def perangkat_di_log(db: AsyncSession) -> list[str]:
    ada = set(await db.scalars(select(MessageLog.device_id).distinct()))
    return sorted(ada | set(settings.device_labels), key=lambda d: (d == "simulasi", d))


async def log_aktivitas(db: AsyncSession, halaman: int = 1) -> Halaman:
    total = await db.scalar(select(func.count()).select_from(ActivityLog)) or 0
    halaman = _halaman(halaman, total)
    baris = list(await db.execute(
        select(ActivityLog, nama_tampil()).outerjoin(User, User.id == ActivityLog.user_id)
        .order_by(ActivityLog.id.desc()).limit(PER_HALAMAN).offset((halaman - 1) * PER_HALAMAN)))
    return Halaman(baris=baris, total=total, halaman=halaman)


async def jumlah(db: AsyncSession) -> tuple[int, int]:
    return (await db.scalar(select(func.count()).select_from(MessageLog)) or 0,
            await db.scalar(select(func.count()).select_from(ActivityLog)) or 0)


def tampil_tool(tools: list, darurat: bool) -> str:
    """get_jadwal_dokter("Anak", "Kamis") · get_info_rs("Jam Besuk"); "filter darurat"; "—"."""
    if darurat:
        return "filter darurat"
    if not tools:
        return "—"
    return " · ".join(f'{t.get("nama")}({", ".join(json.dumps(v, ensure_ascii=False) for v in (t.get("argumen") or {}).values())})'
                      for t in tools)
