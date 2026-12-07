"""Dashboard (drDarsoBot_context.md §7 menu 0): ringkasan dari tabel yang ada, tanpa tabel baru.
Data simulasi (Coba Bot) tidak dihitung: percakapan memang tidak punya baris simulasi, message_log difilter.

Batas hari mengikuti DISPLAY_TIMEZONE; DB menyimpan UTC."""
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.bot.models import MessageLog
from app.bot.tools import HARI
from app.core.config import settings
from app.devices import service as perangkat
from app.devices.models import DeviceEvent
from app.integrations.gowa import GowaError
from app.logs.service import nama_tool
from app.webhook.models import Percakapan, Takeover
from app.webhook.service import takeover_aktif

RENTANG = {"hari": 1, "7": 7, "30": 30}
SIMULASI = "simulasi"


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.DISPLAY_TIMEZONE)


def _utc(lokal: datetime) -> datetime:
    return lokal.astimezone(UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class Periode:
    """[awal, akhir) dalam UTC naif, plus periode pembanding dengan panjang sama."""
    awal: datetime
    akhir: datetime
    banding_awal: datetime
    banding_akhir: datetime
    label_banding: str


def periode(rentang: str, sekarang: datetime | None = None) -> Periode:
    now = (sekarang or datetime.now(_tz())).astimezone(_tz())
    hari_ini = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if rentang == "hari":
        # Hari ini s/d jam ini vs hari yang sama minggu lalu s/d jam yang sama
        lalu = now - timedelta(days=7)
        return Periode(_utc(hari_ini), _utc(now), _utc(hari_ini - timedelta(days=7)), _utc(lalu),
                       f"vs {HARI[lalu.weekday()]} lalu")
    n = RENTANG[rentang]
    awal = hari_ini - timedelta(days=n - 1)
    return Periode(_utc(awal), _utc(now), _utc(awal - timedelta(days=n)), _utc(now - timedelta(days=n)),
                   f"vs {n} hari sebelumnya")


@dataclass
class Ringkasan:
    masuk: int = 0
    masuk_banding: int = 0
    label_banding: str = ""
    dijawab_bot: int = 0
    dibalas_operator: int = 0
    takeover: list[str] = field(default_factory=list)
    error: int = 0
    error_per_sumber: dict[str, int] = field(default_factory=dict)
    per_hari: list[tuple[str, int, bool]] = field(default_factory=list)      # (label, jumlah, hari ini)
    tool: list[tuple[str, int]] = field(default_factory=list)
    latency_rata: float | None = None
    error_terakhir: list[dict] = field(default_factory=list)

    @property
    def perubahan(self) -> int | None:
        if not self.masuk_banding:
            return None
        return round((self.masuk - self.masuk_banding) * 100 / self.masuk_banding)

    @property
    def persen_bot(self) -> str:
        return f"{self.dijawab_bot * 100 / self.masuk:.1f}%".replace(".", ",") if self.masuk else "—"

    @property
    def maks_hari(self) -> int:
        return max((n for _, n, _ in self.per_hari), default=0)

    @property
    def maks_tool(self) -> int:
        return max((n for _, n in self.tool), default=0)


def _penyebab(detail: dict, tools: list) -> str:
    """Kalimat singkat dari langkah detail_json: error SIMRS/LLM pertama, + nama tool bila ada."""
    for l in detail.get("langkah") or []:
        alasan = l.get("error") or (l.get("alasan") if l.get("langkah") == "pesan_cadangan" else None)
        if alasan:
            teks = str(alasan)[:120]
            return f"{teks} · {l['nama']}" if l.get("nama") else teks
    return " · ".join(t.get("nama", "") for t in tools) or "—"


async def ringkasan(db: AsyncSession, rentang: str, device_id: str = "") -> Ringkasan:
    p = periode(rentang)
    r = Ringkasan(label_banding=p.label_banding)
    dev_p = [Percakapan.device_id == device_id] if device_id else []
    dev_l = [MessageLog.device_id == device_id] if device_id else [MessageLog.device_id != SIMULASI]

    def dalam(kolom, awal, akhir):
        return case((kolom >= awal, case((kolom < akhir, 1), else_=0)), else_=0)

    masuk, banding, operator = (await db.execute(
        select(func.coalesce(func.sum(case((Percakapan.arah == "masuk",
                                              dalam(Percakapan.created_at, p.awal, p.akhir)), else_=0)), 0),
               func.coalesce(func.sum(case((Percakapan.arah == "masuk",
                                              dalam(Percakapan.created_at, p.banding_awal, p.banding_akhir)),
                                             else_=0)), 0),
               func.coalesce(func.sum(case((Percakapan.pengirim == "operator",
                                              dalam(Percakapan.created_at, p.awal, p.akhir)), else_=0)), 0))
        .where(Percakapan.created_at >= p.banding_awal, *dev_p))).one()
    r.masuk, r.masuk_banding, r.dibalas_operator = int(masuk), int(banding), int(operator)

    log_q = [MessageLog.created_at >= p.awal, MessageLog.created_at < p.akhir, *dev_l]
    nama = nama_tool()
    kolom_tool = [func.coalesce(func.sum(case((func.json_contains(MessageLog.tools, json.dumps({"nama": t})) == 1, 1),
                                              else_=0)), 0) for t in nama]
    baris = (await db.execute(select(
        func.count(),
        func.coalesce(func.sum(case((MessageLog.status == "error", 1), else_=0)), 0),
        func.coalesce(func.sum(case((func.json_length(MessageLog.tools) == 0, case((MessageLog.darurat.is_(False), 1),
                                                                                  else_=0)), else_=0)), 0),
        func.coalesce(func.sum(case((MessageLog.darurat.is_(True), 1), else_=0)), 0),
        func.avg(MessageLog.latency_ms), *kolom_tool).where(*log_q))).one()
    r.dijawab_bot, r.error = int(baris[0]), int(baris[1])
    r.tool = sorted(zip(nama, (int(x) for x in baris[5:]), strict=True), key=lambda x: -x[1])
    r.tool += [("tanpa tool", int(baris[2])), ("filter darurat", int(baris[3]))]
    r.latency_rata = float(baris[4]) / 1000 if baris[4] is not None else None
    r.error_per_sumber = {s or "lain": int(n) for s, n in await db.execute(
        select(MessageLog.sumber_error, func.count()).where(*log_q, MessageLog.status == "error")
        .group_by(MessageLog.sumber_error).order_by(func.count().desc()))}

    r.takeover = list(await db.scalars(
        select(func.coalesce(func.nullif(User.nama, ""), User.username)).select_from(Takeover)
        .join(User, User.id == Takeover.user_id).where(takeover_aktif(), *(
            [Takeover.device_id == device_id] if device_id else [])).order_by(Takeover.mulai)))

    # Pesan masuk per hari lokal, 7 hari terakhir (selalu 7 hari, apa pun rentangnya)
    tz = _tz()
    hari_ini = datetime.now(tz).date()
    awal7 = _utc(datetime.combine(hari_ini - timedelta(days=6), datetime.min.time(), tz))
    geser = int(datetime.now(tz).utcoffset().total_seconds())
    tgl_lokal = func.date(func.timestampadd(text("SECOND"), geser, Percakapan.created_at))
    per_tgl: dict[date, int] = {t: int(n) for t, n in await db.execute(
        select(tgl_lokal, func.count()).where(Percakapan.arah == "masuk", Percakapan.created_at >= awal7, *dev_p)
        .group_by(tgl_lokal))}
    r.per_hari = [(HARI[d.weekday()][:3], per_tgl.get(d, 0), d == hari_ini)
                  for d in (hari_ini - timedelta(days=i) for i in range(6, -1, -1))]

    for log, nomor in await db.execute(
            select(MessageLog, Percakapan.nomor_wa).outerjoin(Percakapan, Percakapan.id == MessageLog.percakapan_id)
            .where(MessageLog.status == "error", *dev_l).order_by(MessageLog.id.desc()).limit(5)):
        r.error_terakhir.append({"waktu": log.created_at, "sumber": (log.sumber_error or "lain").upper(),
                                 "penyebab": _penyebab(log.detail_json or {}, log.tools or []),
                                 "nomor": nomor, "device_id": log.device_id})
    return r


@dataclass
class StatusPerangkat:
    p: perangkat.Perangkat
    pesan_terakhir: datetime | None
    terputus_sejak: datetime | None


async def status_perangkat(db: AsyncSession, http: httpx.AsyncClient) -> list[StatusPerangkat] | None:
    """None bila GOWA tidak terjangkau."""
    try:
        semua = await perangkat.daftar(http)
    except GowaError:
        return None
    if not semua:
        return []
    ids = [p.id for p in semua]
    terakhir = dict((await db.execute(
        select(Percakapan.device_id, func.max(Percakapan.created_at))
        .where(Percakapan.device_id.in_(ids), Percakapan.arah == "masuk").group_by(Percakapan.device_id))).all())
    # Waktu event "terputus" terakhir per perangkat (dicatat pemantau worker / tombol Putuskan)
    putus = dict((await db.execute(
        select(DeviceEvent.device_id, func.max(DeviceEvent.created_at))
        .where(DeviceEvent.device_id.in_(ids), DeviceEvent.event == "terputus")
        .group_by(DeviceEvent.device_id))).all())
    return [StatusPerangkat(p, terakhir.get(p.id), None if p.terhubung else putus.get(p.id)) for p in semua]


async def perangkat_filter(db: AsyncSession) -> list[str]:
    ada = set(await db.scalars(select(Percakapan.device_id).distinct()))
    return sorted(ada | set(settings.device_labels))
