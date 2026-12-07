"""Alur jawaban bot (drDarsoBot_context.md §5): filter darurat → LLM + tool → jawaban.

`jawab()` tidak menyentuh DB dan tidak mengirim WhatsApp, sehingga dipakai bersama oleh worker (balasan WA)
dan menu Coba Bot. Pemanggil yang menyimpan hasilnya (`buat_log`) di transaksinya sendiri.
"""
import asyncio
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from app.bot import darurat, tools
from app.bot.berkas import knowledge_base, system_prompt
from app.bot.models import TEKS_MAX_LENGTH, MessageLog
from app.core.config import settings
from app.integrations import llm
from app.integrations.llm import LlmError

log = logging.getLogger(__name__)

MAKS_PANGGILAN_LLM = 3       # panggilan terakhir tanpa tools: model wajib menyusun jawaban teks
BULAN = ["Januari", "Februari", "Maret", "April", "Mei", "Juni", "Juli", "Agustus", "September", "Oktober",
         "November", "Desember"]


@dataclass
class Jawaban:
    teks: str
    status: str = "ok"                   # ok | cache | error
    sumber_error: str | None = None      # llm | simrs
    darurat: bool = False
    kata_kunci: str | None = None        # kata kunci darurat yang cocok
    tools: list[dict] = field(default_factory=list)      # [{"nama", "argumen"}]
    tokens: int = 0
    latency_ms: int = 0
    detail: dict = field(default_factory=dict)


def pesan_cadangan() -> str:
    teks = ("Mohon maaf Bapak/Ibu, layanan informasi otomatis sedang mengalami gangguan. Silakan menghubungi "
            "bagian informasi RSUD dr. Darsono pada jam kerja nggih.")
    if settings.HOTLINE_IGD:
        teks += f" Untuk keadaan darurat, IGD 24 jam: {settings.HOTLINE_IGD}."
    return teks


def format_whatsapp(teks: str) -> str:
    """Markdown umum keluaran LLM → format WhatsApp (*tebal*, _miring_); heading jadi teks biasa."""
    teks = re.sub(r"\*\*(.+?)\*\*", r"*\1*", teks, flags=re.S)
    teks = re.sub(r"__(.+?)__", r"_\1_", teks, flags=re.S)
    teks = re.sub(r"^#{1,6}[ \t]+", "", teks, flags=re.M)
    return teks.strip()[:TEKS_MAX_LENGTH]


def hash_nomor(nomor_wa: str) -> str:
    """HMAC, bukan SHA-256 polos: ruang nomor telepon kecil sehingga hash polos mudah ditebak balik."""
    return hmac.new(settings.SECRET_KEY.encode(), nomor_wa.encode(), hashlib.sha256).hexdigest()


def konteks_waktu(sekarang: datetime | None = None) -> str:
    t = sekarang or datetime.now(ZoneInfo(settings.DISPLAY_TIMEZONE))
    return (f"Hari ini {tools.HARI[t.weekday()]}, {t.day} {BULAN[t.month - 1]} {t.year}, "
            f"pukul {t:%H.%M} ({settings.DISPLAY_TIMEZONE}).")


def _ms(mulai: float) -> int:
    return round((time.monotonic() - mulai) * 1000)


async def jawab(http: httpx.AsyncClient, pesan: str, riwayat: list[tuple[str, str]]) -> Jawaban:
    """riwayat: [(role "user"|"assistant", teks)], urut lama → baru, tanpa `pesan` saat ini."""
    mulai = time.monotonic()
    langkah: list[dict] = []

    kunci = darurat.cari_kata_kunci(pesan)
    langkah.append({"langkah": "filter_darurat", "kata_kunci": kunci, "ms": _ms(mulai)})
    if kunci:
        return Jawaban(teks=darurat.template_igd(), darurat=True, kata_kunci=kunci, latency_ms=_ms(mulai),
                       detail={"langkah": langkah})

    prompt, kb = system_prompt(), knowledge_base()
    detail = {"langkah": langkah, "model": settings.LLM_MODEL, "temperature": settings.LLM_TEMPERATURE,
              "simrs_mode": settings.SIMRS_MODE, "versi_prompt": prompt.versi, "versi_kb": kb.versi}
    messages: list[dict] = [
        {"role": "system", "content": f"{prompt.isi}\n\n# Konteks\n\n{konteks_waktu()}"},
        *({"role": role, "content": teks} for role, teks in riwayat),
        {"role": "user", "content": pesan},
    ]
    definisi_tools = tools.definisi(list(kb.topik))
    hasil_tools: list[tools.HasilTool] = []
    tokens = 0

    def gagal_llm(alasan: str) -> Jawaban:
        log.warning("llm_gagal", extra={"alasan": alasan})
        langkah.append({"langkah": "pesan_cadangan", "alasan": alasan})
        return Jawaban(teks=pesan_cadangan(), status="error", sumber_error="llm", tokens=tokens,
                       tools=[{"nama": h.nama, "argumen": h.argumen} for h in hasil_tools],
                       latency_ms=_ms(mulai), detail=detail)

    if not settings.LLM_API_KEY:
        return gagal_llm("LLM_API_KEY belum diisi")

    teks = ""
    for ke in range(1, MAKS_PANGGILAN_LLM + 1):
        t = time.monotonic()
        try:
            resp = await llm.chat(
                http, base_url=settings.LLM_BASE_URL, api_key=settings.LLM_API_KEY, model=settings.LLM_MODEL,
                messages=messages, tools=definisi_tools if ke < MAKS_PANGGILAN_LLM else None,
                temperature=settings.LLM_TEMPERATURE, timeout=settings.LLM_TIMEOUT,
            )
        except LlmError as err:
            langkah.append({"langkah": "llm", "ke": ke, "ms": _ms(t), "error": str(err)})
            return gagal_llm(str(err))
        tokens += resp.tokens
        tool_calls = resp.message.get("tool_calls") or []
        langkah.append({"langkah": "llm", "ke": ke, "ms": _ms(t), "tokens": resp.tokens, "tool_calls": [
            {"nama": (c.get("function") or {}).get("name"), "argumen": (c.get("function") or {}).get("arguments")}
            for c in tool_calls]})
        if not tool_calls:
            teks = resp.message.get("content") or ""
            break

        # Pesan assistant dikirim balik apa adanya (Gemini butuh field tambahan seperti thought signature)
        for c in tool_calls:
            c["id"] = c.get("id") or f"call_{uuid.uuid4().hex[:12]}"
        messages.append({**resp.message, "role": "assistant", "content": resp.message.get("content") or ""})
        dijalankan = await asyncio.gather(*(
            tools.jalankan(http, (c.get("function") or {}).get("name", ""), (c.get("function") or {}).get("arguments"))
            for c in tool_calls
        ))
        for c, h in zip(tool_calls, dijalankan, strict=True):
            hasil_tools.append(h)
            langkah.append({"langkah": "tool", "nama": h.nama, "argumen": h.argumen, "hasil": h.untuk_llm, **(
                {"endpoint": h.simrs.endpoint, "sumber": h.simrs.sumber, "cache": h.simrs.cache, "ms": h.simrs.ms,
                 "error": h.simrs.error} if h.simrs else {})})
            messages.append({"role": "tool", "tool_call_id": c["id"], "name": h.nama,
                             "content": json.dumps(h.untuk_llm, ensure_ascii=False)})

    teks = format_whatsapp(teks)
    if not teks:
        return gagal_llm("LLM tidak menghasilkan teks jawaban")

    status, sumber_error = "ok", None
    cache_simrs = [h.simrs.cache for h in hasil_tools if h.simrs]
    if "gagal" in cache_simrs:
        status, sumber_error = "error", "simrs"
    elif "basi" in cache_simrs:
        status = "cache"
    return Jawaban(teks=teks, status=status, sumber_error=sumber_error, tokens=tokens, latency_ms=_ms(mulai),
                   tools=[{"nama": h.nama, "argumen": h.argumen} for h in hasil_tools], detail=detail)


def buat_log(j: Jawaban, *, device_id: str, nomor_wa: str, pesan: str, percakapan_id: int | None) -> MessageLog:
    """Baris message_log; pemanggil yang menambahkannya ke transaksinya."""
    return MessageLog(
        device_id=device_id, nomor_wa_hash=hash_nomor(nomor_wa), percakapan_id=percakapan_id,
        pesan=pesan[:TEKS_MAX_LENGTH], jawaban=j.teks[:TEKS_MAX_LENGTH],
        model="filter_darurat" if j.darurat else settings.LLM_MODEL[:100], tools=j.tools, darurat=j.darurat,
        tokens=j.tokens, latency_ms=j.latency_ms, status=j.status, sumber_error=j.sumber_error,
        detail_json=j.detail,
    )
