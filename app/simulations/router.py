import json
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.bot import cek
from app.bot.berkas import knowledge_base, system_prompt
from app.core.config import settings
from app.core.database import DbSession
from app.core.dependencies import get_http_client
from app.core.templating import templates
from app.simulations import service
from app.simulations.service import TidakDitemukan

# Coba Bot (drDarsoBot_context.md §7 menu 3, prototype wireframe/prototype/coba-bot.html).
router = APIRouter(prefix="/coba-bot", tags=["simulations"], dependencies=[Depends(require_csrf)])

HttpClient = Annotated[httpx.AsyncClient, Depends(get_http_client)]
Sesi = Annotated[str, Form(max_length=16)]


def _proses(log) -> dict:
    """Konteks inspektur "Proses jawaban" untuk satu baris message_log."""
    langkah = (log.detail_json or {}).get("langkah", [])
    if log.darurat or (log.status == "error" and not log.tools):
        pemeriksaan, judul = [], ""
    elif log.tools:
        pemeriksaan, judul = cek.cek_data(log.jawaban, langkah), "Cek data"
    else:
        pemeriksaan, judul = cek.cek_guardrail(log.jawaban, log.pesan), "Cek guardrail"
    return {"log": log, "langkah": langkah, "pemeriksaan": pemeriksaan, "judul_cek": judul,
            "json": json.dumps({"pesan": log.pesan, "jawaban": log.jawaban, "tools": log.tools,
                                "status": log.status, "tokens": log.tokens, "latency_ms": log.latency_ms,
                                **(log.detail_json or {})}, ensure_ascii=False, indent=2)}


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession, sesi: str = ""):
    if not service.sesi_valid(sesi):
        sesi = service.sesi_baru()
    async with db.begin():
        logs = await service.riwayat(db, user.id, sesi)
    return templates.TemplateResponse(request=request, name="simulations/index.html", context={
        "user": user, "sesi": sesi, "logs": logs, "proses": _proses(logs[-1]) if logs else None,
        "env": {"simrs": settings.SIMRS_MODE, "model": settings.LLM_MODEL, "temperature": settings.LLM_TEMPERATURE,
                "prompt": system_prompt().versi, "kb": knowledge_base().versi},
    })


@router.post("/kirim")
async def kirim(request: Request, user: CurrentUserDep, db: DbSession, http: HttpClient, sesi: Sesi,
                pesan: Annotated[str, Form(max_length=4000)] = ""):
    pesan = pesan.strip()
    if not service.sesi_valid(sesi):
        raise HTTPException(status_code=400, detail="Sesi simulasi tidak valid. Muat ulang halaman.")
    if not pesan:
        raise HTTPException(status_code=400, detail="Pesan kosong.")
    log = await service.kirim(db, http, user.id, sesi, pesan)
    # Pasangan pesan ditambahkan ke chat; inspektur diganti lewat hx-swap-oob. URL memuat sesi agar reload
    # tetap di percakapan yang sama.
    return templates.TemplateResponse(
        request=request, name="simulations/_kirim.html", context={"log": log, "proses": _proses(log)},
        headers={"HX-Push-Url": f"/coba-bot?sesi={sesi}"},
    )


@router.get("/proses/{log_id}")
async def proses(request: Request, user: CurrentUserDep, db: DbSession, log_id: int):
    try:
        log = await service.ambil(db, log_id)
    except TidakDitemukan:
        raise HTTPException(status_code=404) from None
    return templates.TemplateResponse(request=request, name="simulations/_proses.html", context=_proses(log))


@router.post("/kasus-uji/{log_id}")
async def kasus_uji(request: Request, user: CurrentUserDep, db: DbSession, log_id: int, sesi: Sesi):
    try:
        kasus_id = await service.jadikan_kasus_uji(db, user.id, log_id, sesi)
    except TidakDitemukan:
        raise HTTPException(status_code=404) from None
    return templates.TemplateResponse(
        request=request, name="components/_toast.html",
        context={"message": f"Ditambahkan ke kasus_uji.yaml sebagai \"{kasus_id}\"."},
        headers={"HX-Retarget": "#toast", "HX-Reswap": "innerHTML"},
    )
