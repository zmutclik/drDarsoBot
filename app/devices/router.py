from datetime import UTC, datetime
from typing import Annotated

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.database import DbSession
from app.core.dependencies import get_http_client
from app.core.templating import templates
from app.devices import service
from app.devices.service import SudahTerhubung, TidakValid
from app.integrations.gowa import GowaError

# Perangkat (drDarsoBot_context.md §7 menu 4, prototype wireframe/prototype/perangkat.html).
router = APIRouter(prefix="/perangkat", tags=["devices"], dependencies=[Depends(require_csrf)])

HttpClient = Annotated[httpx.AsyncClient, Depends(get_http_client)]
D = Annotated[str, Form(max_length=100)]


def _url(device_id: str) -> str:
    return str(httpx.URL("/perangkat", params={"d": device_id}))


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession, http: HttpClient, d: str = ""):
    try:
        semua, galat = await service.daftar(http), None
    except GowaError:
        semua, galat = [], "GOWA tidak dapat dihubungi: daftar & status perangkat tidak tersedia."
    pilih = next((p for p in semua if p.id == d), semua[0] if semua else None)
    stat = await service.statistik(db, pilih.id) if pilih else None
    return templates.TemplateResponse(request=request, name="devices/index.html", context={
        "user": user, "semua": semua, "pilih": pilih, "stat": stat, "galat": galat})


@router.post("/tambah")
async def tambah(request: Request, user: CurrentUserDep, db: DbSession, http: HttpClient,
                 device_id: Annotated[str, Form(max_length=100)] = ""):
    try:
        await service.tambah(db, http, user.id, device_id)
    except TidakValid as err:
        raise HTTPException(status_code=422, detail=str(err)) from None
    except GowaError:
        raise HTTPException(status_code=502) from None
    return Response(status_code=204, headers={"HX-Redirect": _url(device_id.strip())})


@router.post("/hubungkan")
async def hubungkan(request: Request, user: CurrentUserDep, http: HttpClient, d: D):
    try:
        nama, detik = await service.minta_qr(http, d)
    except SudahTerhubung:
        return Response(status_code=204, headers={"HX-Redirect": _url(d)})
    except GowaError:
        raise HTTPException(status_code=502) from None
    return templates.TemplateResponse(request=request, name="devices/_qr.html", context={
        "d": d, "nama": nama, "detik": detik, "sampai": service.kedaluwarsa(detik)})


@router.post("/hubungkan-kode")
async def hubungkan_kode(request: Request, user: CurrentUserDep, http: HttpClient, d: D,
                         nomor: Annotated[str, Form(max_length=32)] = ""):
    try:
        kode = await service.minta_kode(http, d, nomor)
    except TidakValid as err:
        raise HTTPException(status_code=422, detail=str(err)) from None
    except SudahTerhubung:
        return Response(status_code=204, headers={"HX-Redirect": _url(d)})
    except GowaError:
        raise HTTPException(status_code=502) from None
    return templates.TemplateResponse(request=request, name="devices/_kode.html", context={
        "d": d, "kode": kode, "nomor": service.normalisasi_nomor(nomor), "detik": service.MASA_KODE,
        "sampai": service.kedaluwarsa(service.MASA_KODE)})


@router.get("/cek-login")
async def cek_login(request: Request, user: CurrentUserDep, db: DbSession, http: HttpClient, d: str, sampai: int,
                    cara: str = "qr"):
    """Polling selama QR/kode tampil: terhubung → muat ulang halaman; habis → tawarkan ulang; selain itu 204."""
    keterangan = "Kode pairing dimasukkan di HP" if cara == "kode" else "QR dipindai dari web"
    try:
        if await service.cek_login(db, http, user.id, d, keterangan):
            return Response(status_code=204, headers={"HX-Redirect": _url(d)})
    except GowaError:
        pass                                          # sementara tidak terjangkau: coba lagi di polling berikutnya
    if datetime.now(UTC).timestamp() > sampai:
        return templates.TemplateResponse(request=request, name="devices/_qr_habis.html",
                                          context={"d": d, "cara": cara})
    return Response(status_code=204)


@router.get("/qr/{nama}")
async def qr(nama: str, user: CurrentUserDep, http: HttpClient):
    if not service.qr_valid(nama):
        raise HTTPException(status_code=404)
    try:
        isi = await service.ambil_qr(http, nama)
    except GowaError:
        raise HTTPException(status_code=404) from None
    return Response(content=isi, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/putuskan")
async def putuskan(request: Request, user: CurrentUserDep, db: DbSession, http: HttpClient, d: D):
    try:
        await service.putuskan(db, http, user.id, d)
    except GowaError:
        raise HTTPException(status_code=502) from None
    return Response(status_code=204, headers={"HX-Redirect": _url(d)})
