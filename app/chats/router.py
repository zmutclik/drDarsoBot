import hashlib
from datetime import UTC, datetime
import json
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.chats import service
from app.chats.service import Konflik, TidakDitemukan
from app.core.database import DbSession
from app.core.dependencies import get_http_client
from app.core.templating import templates
from app.integrations.gowa import GowaError

# Live Chats (drDarsoBot_context.md §7 menu 1, prototype wireframe/prototype/live-chats.html).
# Daftar & panel chat diperbarui dengan polling htmx; server menjawab 204 (tanpa swap) bila tidak ada perubahan.
router = APIRouter(prefix="/live-chats", tags=["chats"], dependencies=[Depends(require_csrf)])

HttpClient = Annotated[httpx.AsyncClient, Depends(get_http_client)]
D = Annotated[str, Form(max_length=100)]
N = Annotated[str, Form(max_length=32)]


def _versi(isi: str) -> str:
    return hashlib.sha256(isi.encode()).hexdigest()[:16]


async def _konteks_daftar(db, user, q: str) -> dict:
    ringkasan = await service.daftar(db, q)
    kelompok = {k: [r for r in ringkasan if r.kelompok == k] for k in ("perhatian", "operator", "bot")}
    darurat = max((p.id for r in ringkasan for p in r.perhatian if p.jenis == "darurat"), default=0)
    return {"kelompok": kelompok, "darurat_terakhir": darurat, "user": user, "q": q,
            "sekarang": datetime.now(UTC).replace(tzinfo=None)}     # DATETIME DB = UTC tanpa zona


def _render_daftar(request: Request, ctx: dict, v: str = "") -> Response:
    isi = templates.get_template("chats/_daftar_isi.html").render({**ctx, "request": request})
    versi = _versi(isi)
    if v == versi:
        return Response(status_code=204)
    return templates.TemplateResponse(request=request, name="chats/_daftar.html",
                                      context={**ctx, "isi": isi, "versi": versi})


def _versi_chat(det: service.Detail) -> str:
    t = det.takeover
    data = [det.baris[-1].waktu.isoformat() if det.baris else "", len(det.baris),
            [p.id for p in det.perhatian], t and (t.id, t.aktivitas_terakhir.isoformat())]
    return _versi(json.dumps(data, default=str))


async def _render_chat(request: Request, db, user, d: str, n: str, v: str = "", **headers) -> Response:
    try:
        det = await service.detail(db, d, n)
    except TidakDitemukan:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.") from None
    versi = _versi_chat(det)
    if v == versi:
        return Response(status_code=204)
    return templates.TemplateResponse(
        request=request, name="chats/_chat.html",
        context={"det": det, "user": user, "versi": versi, "balasan_cepat": service.balasan_cepat()},
        headers=headers,
    )


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession, d: str = "", n: str = "", q: str = ""):
    ctx = await _konteks_daftar(db, user, q)
    daftar = _render_daftar(request, ctx).body.decode()
    chat = ""
    if d and n:
        try:
            chat = (await _render_chat(request, db, user, d, n)).body.decode()
        except HTTPException:
            chat = ""
    return templates.TemplateResponse(request=request, name="chats/index.html",
                                      context={"user": user, "daftar": daftar, "chat": chat, "q": q})


@router.get("/daftar")
async def daftar(request: Request, user: CurrentUserDep, db: DbSession, q: str = "", v: str = ""):
    return _render_daftar(request, await _konteks_daftar(db, user, q), v)


@router.get("/chat")
async def chat(request: Request, user: CurrentUserDep, db: DbSession, d: str, n: str, v: str = ""):
    return await _render_chat(request, db, user, d, n, v)


# Aksi: jawabannya panel chat terbaru; HX-Trigger memperbarui daftar kiri seketika.
BERUBAH = {"HX-Trigger": "percakapan-berubah"}


@router.post("/ambil-alih")
async def ambil_alih(request: Request, user: CurrentUserDep, db: DbSession, d: D, n: N):
    try:
        await service.ambil_alih(db, user.id, d, n)
    except TidakDitemukan:
        raise HTTPException(status_code=404, detail="Percakapan tidak ditemukan.") from None
    except Konflik as err:
        raise HTTPException(status_code=409, detail=str(err)) from None
    return await _render_chat(request, db, user, d, n, **BERUBAH)


@router.post("/kembalikan")
async def kembalikan(request: Request, user: CurrentUserDep, db: DbSession, d: D, n: N):
    await service.kembalikan(db, user.id, d, n)
    return await _render_chat(request, db, user, d, n, **BERUBAH)


@router.post("/tandai-dicek")
async def tandai_dicek(request: Request, user: CurrentUserDep, db: DbSession, d: D, n: N):
    await service.tandai_dicek(db, user.id, d, n)
    return await _render_chat(request, db, user, d, n, **BERUBAH)


@router.post("/kirim")
async def kirim(request: Request, user: CurrentUserDep, db: DbSession, http: HttpClient, d: D, n: N,
                teks: Annotated[str, Form(max_length=4000)] = ""):
    try:
        await service.kirim_operator(db, http, user.id, d, n, teks)
    except Konflik as err:
        raise HTTPException(status_code=409, detail=str(err)) from None
    except GowaError:
        raise HTTPException(status_code=502) from None
    return await _render_chat(request, db, user, d, n, **BERUBAH)


