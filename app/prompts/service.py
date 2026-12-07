"""Prompt & Info RS (drDarsoBot_context.md §7 menu 2): sunting prompts/system.md dan kb/info_rs.md dari web.

- Simpan: cek versi (hash isi saat editor dibuka) agar dua pengguna tidak saling menimpa diam-diam; isi lama
  dicadangkan dulu ke `<nama>.YYYYMMDD-HHMMSS.bak` di folder yang sama; file ditulis atomik (tmp + rename).
- Pulihkan: isi saat ini dicadangkan dulu, lalu isi cadangan ditulis.
- Bot membaca ulang file bila mtime berubah (app/bot/berkas.py): berlaku untuk pesan berikutnya tanpa restart.
"""
import hashlib
import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, nama_tampil
from app.bot.berkas import parse_kb
from app.core.config import settings
from app.logs.service import catat
from app.prompts.models import RiwayatBerkas

ISI_MAX_LENGTH = 100_000
RE_CADANGAN = re.compile(r"^[\w-]+\.\d{8}-\d{6}(-\d+)?\.bak$")


@dataclass(frozen=True)
class Jenis:
    kunci: str
    judul: str
    setting: str           # nama atribut settings berisi path


BERKAS = {
    "system": Jenis("system", "System Prompt", "SYSTEM_PROMPT_PATH"),
    "info_rs": Jenis("info_rs", "Info RS", "KB_PATH"),
}


class TidakValid(Exception):
    def __init__(self, pesan: list[str]):
        super().__init__("; ".join(pesan))
        self.pesan = pesan


class Konflik(Exception):
    pass


class TidakDitemukan(Exception):
    pass


def path(berkas: str) -> Path:
    return Path(getattr(settings, BERKAS[berkas].setting))


def versi(isi: str) -> str:
    return hashlib.sha256(isi.encode()).hexdigest()[:8]     # sama dengan app/bot/berkas.py


def baca(berkas: str) -> str:
    return path(berkas).read_text(encoding="utf-8")


def ringkasan(berkas: str, isi: str) -> str:
    if berkas == "info_rs":
        return f"{len(parse_kb(isi))} topik"
    return f"{len(isi):,} karakter".replace(",", ".")


def validasi(berkas: str, isi: str) -> list[str]:
    salah = []
    if not isi.strip():
        salah.append("Isi tidak boleh kosong.")
    if len(isi) > ISI_MAX_LENGTH:
        salah.append(f"Isi terlalu panjang (maks. {ISI_MAX_LENGTH:,} karakter).".replace(",", "."))
    if berkas == "info_rs" and isi.strip():
        judul = [m.strip() for m in re.findall(r"^##[ \t]+(.+)$", re.sub(r"<!--.*?-->", "", isi, flags=re.S), flags=re.M)]
        if not judul:
            salah.append("Info RS harus punya minimal satu topik berjudul \"## <topik>\".")
        ganda = sorted({j for j in judul if judul.count(j) > 1})
        if ganda:
            salah.append(f"Topik ganda: {', '.join(ganda)}.")
    return salah


def _tulis_atomik(p: Path, isi: str) -> None:
    tmp = p.with_name(f".{p.name}.tmp")
    tmp.write_text(isi, encoding="utf-8")
    os.replace(tmp, p)


def _cadangkan(p: Path, isi: str) -> str:
    waktu = datetime.now(ZoneInfo(settings.DISPLAY_TIMEZONE)).strftime("%Y%m%d-%H%M%S")
    nama, n = f"{p.stem}.{waktu}.bak", 2
    while (p.parent / nama).exists():
        nama, n = f"{p.stem}.{waktu}-{n}.bak", n + 1
    (p.parent / nama).write_text(isi, encoding="utf-8")
    return nama


async def simpan(db: AsyncSession, user_id: int, berkas: str, isi: str, versi_awal: str) -> bool:
    """False bila isi tidak berubah (tidak ada cadangan & catatan)."""
    isi = isi.replace("\r\n", "\n")
    if salah := validasi(berkas, isi):
        raise TidakValid(salah)
    p = path(berkas)
    lama = baca(berkas)
    if versi(lama) != versi_awal:
        raise Konflik("File sudah diubah sejak editor dibuka. Salin perubahan Anda, lalu muat ulang halaman.")
    if isi == lama:
        return False
    cadangan = _cadangkan(p, lama)
    _tulis_atomik(p, isi)
    async with db.begin():
        db.add(RiwayatBerkas(berkas=berkas, aksi="simpan", cadangan=cadangan, user_id=user_id))
        catat(db, user_id, "simpan_berkas", f"{p.name} · {ringkasan(berkas, isi)} · cadangan {cadangan}")
    return True


async def _cadangan(db: AsyncSession, riwayat_id: int) -> tuple[RiwayatBerkas, Path]:
    r = await db.get(RiwayatBerkas, riwayat_id)
    if r is None or r.berkas not in BERKAS or not r.cadangan or not RE_CADANGAN.match(r.cadangan):
        raise TidakDitemukan
    p = path(r.berkas).parent / r.cadangan
    if not p.is_file():
        raise TidakDitemukan
    return r, p


async def lihat(db: AsyncSession, riwayat_id: int) -> tuple[RiwayatBerkas, str]:
    r, p = await _cadangan(db, riwayat_id)
    return r, p.read_text(encoding="utf-8")


async def pulihkan(db: AsyncSession, user_id: int, riwayat_id: int) -> str:
    """Mengembalikan kunci berkas yang dipulihkan."""
    async with db.begin():
        r, p_bak = await _cadangan(db, riwayat_id)
    p = path(r.berkas)
    cadangan = _cadangkan(p, baca(r.berkas))
    _tulis_atomik(p, p_bak.read_text(encoding="utf-8"))
    async with db.begin():
        db.add(RiwayatBerkas(berkas=r.berkas, aksi="pulihkan", cadangan=cadangan, user_id=user_id))
        catat(db, user_id, "pulihkan_berkas", f"{p.name} ← {r.cadangan} · cadangan {cadangan}")
    return r.berkas


@dataclass
class Keadaan:
    jenis: Jenis
    path: str
    isi: str
    versi: str
    ringkasan: str
    terakhir: RiwayatBerkas | None
    terakhir_oleh: str | None
    diubah: datetime                          # mtime file (UTC naif, seperti kolom DB)
    cadangan: list[tuple[RiwayatBerkas, str | None]]


async def keadaan(db: AsyncSession, berkas: str) -> Keadaan:
    p = path(berkas)
    isi = baca(berkas)
    rows = list(await db.execute(
        select(RiwayatBerkas, nama_tampil()).outerjoin(User, User.id == RiwayatBerkas.user_id)
        .where(RiwayatBerkas.berkas == berkas).order_by(RiwayatBerkas.id.desc()).limit(200)
    ))
    cadangan = [(r, nama) for r, nama in rows if r.cadangan and (p.parent / r.cadangan).is_file()]
    return Keadaan(
        jenis=BERKAS[berkas], path=str(p), isi=isi, versi=versi(isi), ringkasan=ringkasan(berkas, isi),
        terakhir=rows[0][0] if rows else None, terakhir_oleh=rows[0][1] if rows else None,
        diubah=datetime.fromtimestamp(p.stat().st_mtime, UTC).replace(tzinfo=None), cadangan=cadangan,
    )
