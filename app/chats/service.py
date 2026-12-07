"""Live Chats (drDarsoBot_context.md §5 Takeover, §7 menu 1): daftar percakapan berprioritas, detail percakapan,
ambil alih / kembalikan ke bot, tandai sudah dicek, dan balasan operator lewat GOWA."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import httpx
import yaml
from sqlalchemy import and_, func, literal_column, select, tuple_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, nama_tampil
from app.bot.models import MessageLog
from app.core.config import settings
from app.core.database import db_now_plus, db_time_plus
from app.core.format import label_perangkat, nomor_samaran
from app.integrations import gowa
from app.logs.service import catat
from app.webhook.models import PESAN_MAX_LENGTH, Percakapan, Perhatian, Takeover
from app.webhook.service import takeover_aktif

MAKS_PERCAKAPAN = 100        # daftar kiri: percakapan terbaru
MAKS_PESAN = 100             # panel kanan: pesan terbaru
BALASAN_CEPAT_PATH = "prompts/balasan_cepat.yaml"


class TidakDitemukan(Exception):
    pass


class Konflik(Exception):
    """Aksi ditolak karena keadaan percakapan (diambil alih operator lain, bukan takeover milik user, dsb.)."""


@dataclass
class Ringkasan:
    device_id: str
    nomor_wa: str
    terakhir: Percakapan
    belum_dibalas: int = 0
    menunggu_sejak: datetime | None = None
    perhatian: list[Perhatian] = field(default_factory=list)
    takeover: Takeover | None = None
    operator: str | None = None

    @property
    def kelompok(self) -> str:
        if self.takeover:
            return "operator"
        return "perhatian" if self.perhatian else "bot"


@dataclass
class Baris:
    """Satu baris linimasa panel chat: pesan, atau baris sistem (takeover mulai/selesai)."""
    waktu: datetime
    pesan: Percakapan | None = None
    tool: str | None = None              # chip tool untuk pesan bot
    sistem: str | None = None


@dataclass
class Detail:
    device_id: str
    nomor_wa: str
    baris: list[Baris]
    perhatian: list[Perhatian]
    takeover: Takeover | None
    operator: str | None
    sisa_detik: int = 0


def _percakapan(model, device_id: str, nomor_wa: str):
    return and_(model.device_id == device_id, model.nomor_wa == nomor_wa)


def _cari_nomor(cari: str) -> str:
    angka = "".join(c for c in cari if c.isdigit())
    return "62" + angka[1:] if angka.startswith("0") else angka


async def daftar(db: AsyncSession, cari: str = "") -> list[Ringkasan]:
    q = select(Percakapan.device_id, Percakapan.nomor_wa, func.max(Percakapan.id).label("last_id")) \
        .group_by(Percakapan.device_id, Percakapan.nomor_wa)
    if nomor := _cari_nomor(cari):
        q = q.where(Percakapan.nomor_wa.contains(nomor))
    kunci = (await db.execute(q.order_by(func.max(Percakapan.id).desc()).limit(MAKS_PERCAKAPAN))).all()
    if not kunci:
        return []
    pasangan = [(k.device_id, k.nomor_wa) for k in kunci]
    terakhir = {p.id: p for p in await db.scalars(select(Percakapan).where(Percakapan.id.in_([k.last_id for k in kunci])))}
    hasil = {(k.device_id, k.nomor_wa): Ringkasan(k.device_id, k.nomor_wa, terakhir[k.last_id]) for k in kunci}

    # Pesan pasien setelah balasan terakhir (bot/operator) = belum dibalas
    k = Percakapan.__table__.alias("k")
    balasan_terakhir = select(func.coalesce(func.max(k.c.id), 0)).where(
        k.c.device_id == Percakapan.device_id, k.c.nomor_wa == Percakapan.nomor_wa, k.c.arah == "keluar",
    ).scalar_subquery()
    for r in await db.execute(
        select(Percakapan.device_id, Percakapan.nomor_wa, func.count(), func.min(Percakapan.created_at))
        .where(tuple_(Percakapan.device_id, Percakapan.nomor_wa).in_(pasangan), Percakapan.arah == "masuk",
               Percakapan.id > balasan_terakhir)
        .group_by(Percakapan.device_id, Percakapan.nomor_wa)
    ):
        hasil[(r[0], r[1])].belum_dibalas, hasil[(r[0], r[1])].menunggu_sejak = r[2], r[3]

    for p in await db.scalars(select(Perhatian).where(
        tuple_(Perhatian.device_id, Perhatian.nomor_wa).in_(pasangan), Perhatian.dicek_at.is_(None),
    ).order_by(Perhatian.id)):
        hasil[(p.device_id, p.nomor_wa)].perhatian.append(p)

    for t, nama in await db.execute(
        select(Takeover, nama_tampil()).outerjoin(User, User.id == Takeover.user_id)
        .where(tuple_(Takeover.device_id, Takeover.nomor_wa).in_(pasangan), takeover_aktif())
    ):
        hasil[(t.device_id, t.nomor_wa)].takeover, hasil[(t.device_id, t.nomor_wa)].operator = t, nama
    return list(hasil.values())


def _chip_tool(log: MessageLog) -> str | None:
    if log.darurat:
        return "filter darurat · tanpa LLM"
    if not log.tools:
        return None
    return ", ".join(
        f'{t["nama"]}({", ".join(f"{k}: \"{v}\"" for k, v in t["argumen"].items())})' for t in log.tools
    )


async def detail(db: AsyncSession, device_id: str, nomor_wa: str) -> Detail:
    pesan = list(await db.scalars(
        select(Percakapan).where(_percakapan(Percakapan, device_id, nomor_wa))
        .order_by(Percakapan.id.desc()).limit(MAKS_PESAN)
    ))[::-1]
    if not pesan:
        raise TidakDitemukan
    chip = {log.percakapan_id: _chip_tool(log) for log in await db.scalars(
        select(MessageLog).where(MessageLog.percakapan_id.in_([p.id for p in pesan if p.pengirim == "bot"])))}
    baris = [Baris(waktu=p.created_at, pesan=p, tool=chip.get(p.id)) for p in pesan]

    nama = User.__table__.alias("nama")
    nama_selesai = User.__table__.alias("nama_selesai")
    batas = settings.TAKEOVER_TIMEOUT_MENIT * 60
    for t, operator, pelepas, lewat_batas in await db.execute(
        select(Takeover, nama.c.username, nama_selesai.c.username,
               Takeover.aktivitas_terakhir <= db_now_plus(-batas))
        .outerjoin(nama, nama.c.id == Takeover.user_id).outerjoin(nama_selesai, nama_selesai.c.id == Takeover.selesai_oleh)
        .where(_percakapan(Takeover, device_id, nomor_wa), Takeover.mulai >= pesan[0].created_at)
    ):
        baris.append(Baris(waktu=t.mulai, sistem=f"{operator or 'Operator'} mengambil alih"))
        if t.selesai is not None:
            oleh = f"oleh {pelepas}" if pelepas else "otomatis"
            baris.append(Baris(waktu=t.selesai, sistem=f"Dikembalikan ke bot ({oleh})"))
        elif lewat_batas:        # kedaluwarsa, belum dirapikan maintenance
            baris.append(Baris(waktu=t.aktivitas_terakhir + timedelta(seconds=batas),
                               sistem="Dikembalikan ke bot (otomatis)"))
    baris.sort(key=lambda b: (b.waktu, b.sistem is None))

    aktif = (await db.execute(
        select(Takeover, nama_tampil(), func.timestampdiff(
            literal_column("SECOND"), func.now(), db_time_plus(Takeover.aktivitas_terakhir, batas)))
        .outerjoin(User, User.id == Takeover.user_id)
        .where(_percakapan(Takeover, device_id, nomor_wa), takeover_aktif())
    )).one_or_none()
    perhatian = list(await db.scalars(select(Perhatian).where(
        _percakapan(Perhatian, device_id, nomor_wa), Perhatian.dicek_at.is_(None)).order_by(Perhatian.id)))
    return Detail(device_id=device_id, nomor_wa=nomor_wa, baris=baris, perhatian=perhatian,
                  takeover=aktif[0] if aktif else None, operator=aktif[1] if aktif else None,
                  sisa_detik=max(int(aktif[2]), 0) if aktif else 0)


async def _tutup_kedaluwarsa(db: AsyncSession, device_id: str, nomor_wa: str) -> None:
    batas = settings.TAKEOVER_TIMEOUT_MENIT * 60
    await db.execute(
        update(Takeover)
        .where(_percakapan(Takeover, device_id, nomor_wa), Takeover.aktif.is_(True),
               Takeover.aktivitas_terakhir <= db_now_plus(-batas))
        .values(aktif=None, selesai=db_time_plus(Takeover.aktivitas_terakhir, batas))
    )


async def _ada(db: AsyncSession, device_id: str, nomor_wa: str) -> bool:
    return await db.scalar(select(Percakapan.id).where(_percakapan(Percakapan, device_id, nomor_wa)).limit(1)) is not None


def _keterangan(device_id: str, nomor_wa: str) -> str:
    return f"{nomor_samaran(nomor_wa)} · {label_perangkat(device_id)}"


async def ambil_alih(db: AsyncSession, user_id: int, device_id: str, nomor_wa: str) -> None:
    try:
        async with db.begin():
            if not await _ada(db, device_id, nomor_wa):
                raise TidakDitemukan
            await _tutup_kedaluwarsa(db, device_id, nomor_wa)
            ada = (await db.execute(
                select(Takeover, nama_tampil()).outerjoin(User, User.id == Takeover.user_id)
                .where(_percakapan(Takeover, device_id, nomor_wa), Takeover.aktif.is_(True)).with_for_update()
            )).one_or_none()
            if ada:
                if ada[0].user_id != user_id:
                    raise Konflik(f"Percakapan sedang ditangani {ada[1] or 'operator lain'}.")
                ada[0].aktivitas_terakhir = func.now()
                return
            db.add(Takeover(device_id=device_id, nomor_wa=nomor_wa, user_id=user_id))
            # Diambil alih = perhatian selesai ditangani
            await db.execute(
                update(Perhatian).where(_percakapan(Perhatian, device_id, nomor_wa), Perhatian.dicek_at.is_(None))
                .values(dicek_oleh=user_id, dicek_at=func.now())
            )
            catat(db, user_id, "takeover", _keterangan(device_id, nomor_wa))
    except IntegrityError:
        # Dua operator menekan "Ambil alih" bersamaan: yang kalah menabrak uq_takeover_aktif
        raise Konflik("Percakapan baru saja diambil alih operator lain.") from None


async def kembalikan(db: AsyncSession, user_id: int, device_id: str, nomor_wa: str) -> None:
    async with db.begin():
        await _tutup_kedaluwarsa(db, device_id, nomor_wa)
        hasil = await db.execute(
            update(Takeover).where(_percakapan(Takeover, device_id, nomor_wa), Takeover.aktif.is_(True))
            .values(aktif=None, selesai=func.now(), selesai_oleh=user_id)
        )
        if hasil.rowcount:
            catat(db, user_id, "kembalikan_ke_bot", _keterangan(device_id, nomor_wa))


async def tandai_dicek(db: AsyncSession, user_id: int, device_id: str, nomor_wa: str) -> None:
    async with db.begin():
        hasil = await db.execute(
            update(Perhatian).where(_percakapan(Perhatian, device_id, nomor_wa), Perhatian.dicek_at.is_(None))
            .values(dicek_oleh=user_id, dicek_at=func.now())
        )
        if hasil.rowcount:
            catat(db, user_id, "tandai_dicek", _keterangan(device_id, nomor_wa))


async def kirim_operator(
    db: AsyncSession, http: httpx.AsyncClient, user_id: int, device_id: str, nomor_wa: str, teks: str,
) -> None:
    teks = teks.strip()[:PESAN_MAX_LENGTH]
    if not teks:
        raise Konflik("Pesan kosong.")
    # 1. Validasi (transaksi singkat): hanya operator pemilik takeover aktif yang boleh membalas
    async with db.begin():
        takeover = await db.scalar(select(Takeover).where(
            _percakapan(Takeover, device_id, nomor_wa), takeover_aktif()))
        if takeover is None or takeover.user_id != user_id:
            raise Konflik("Ambil alih percakapan ini dulu untuk membalas.")
        jid = await db.scalar(select(Percakapan.jid).where(_percakapan(Percakapan, device_id, nomor_wa))
                              .order_by(Percakapan.id.desc()).limit(1))
    # 2. Kirim di luar transaksi, lewat perangkat yang sama dengan percakapan
    wa_message_id = await gowa.kirim_teks(
        http, base_url=settings.GOWA_BASE_URL, basic_auth=settings.GOWA_BASIC_AUTH, device_id=device_id,
        tujuan=jid, pesan=teks, timeout=settings.GOWA_TIMEOUT,
    )
    # 3. Catat + perpanjang takeover (aktivitas operator)
    async with db.begin():
        db.add(Percakapan(device_id=device_id, nomor_wa=nomor_wa, jid=jid, pesan=teks, arah="keluar",
                          pengirim="operator", user_id=user_id, wa_message_id=wa_message_id))
        await db.execute(update(Takeover).where(Takeover.id == takeover.id, Takeover.aktif.is_(True))
                         .values(aktivitas_terakhir=func.now()))


def balasan_cepat() -> list[dict]:
    """Template balasan cepat operator dari prompts/balasan_cepat.yaml (diedit langsung di file)."""
    try:
        data = yaml.safe_load(Path(BALASAN_CEPAT_PATH).read_text(encoding="utf-8")) or []
    except (OSError, yaml.YAMLError):
        return []
    return [{"label": str(x["label"]), "teks": str(x["teks"])} for x in data
            if isinstance(x, dict) and x.get("label") and x.get("teks")]
