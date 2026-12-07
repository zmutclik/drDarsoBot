from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import Response

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.auth.service import PASSWORD_MIN_LENGTH
from app.core.database import DbSession
from app.core.templating import templates
from app.users import service
from app.users.service import TidakValid

# Pengguna (drDarsoBot_context.md §7 menu 6, prototype wireframe/prototype/pengguna.html).
router = APIRouter(prefix="/pengguna", tags=["users"], dependencies=[Depends(require_csrf)])

Teks = Annotated[str, Form(max_length=100)]
Sandi = Annotated[str, Form(max_length=200)]
RELOAD = {"HX-Redirect": "/pengguna"}


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession):
    semua = await service.daftar(db)
    return templates.TemplateResponse(request=request, name="users/index.html", context={
        "user": user, "semua": semua, "jumlah_aktif": sum(b.aktif for b in semua)})


def _form(request: Request, nama: str, status_code: int = 200, **ctx):
    return templates.TemplateResponse(request=request, name=f"users/{nama}.html", status_code=status_code,
                                      context={"min_password": PASSWORD_MIN_LENGTH, **ctx})


@router.get("/tambah")
async def form_tambah(request: Request, user: CurrentUserDep):
    return _form(request, "_tambah", nilai={})


@router.post("/tambah")
async def tambah(request: Request, user: CurrentUserDep, db: DbSession, nama: Teks = "", username: Teks = "",
                 password: Sandi = "", ulangi: Sandi = ""):
    try:
        await service.tambah(db, user.id, nama, username, password, ulangi)
    except TidakValid as err:
        # Password tidak dikembalikan ke form
        return _form(request, "_tambah", 422, nilai={"nama": nama, "username": username}, salah=err)
    return Response(status_code=204, headers=RELOAD)


async def _target(db, user_id: int):
    try:
        return await service.ambil(db, user_id)
    except LookupError:
        raise HTTPException(status_code=404) from None


@router.get("/{user_id}/reset")
async def form_reset(request: Request, user: CurrentUserDep, db: DbSession, user_id: int):
    return _form(request, "_reset", target=await _target(db, user_id), sendiri=user_id == user.id)


@router.post("/{user_id}/reset")
async def reset(request: Request, user: CurrentUserDep, db: DbSession, user_id: int,
                password: Sandi = "", ulangi: Sandi = ""):
    target = await _target(db, user_id)
    try:
        await service.reset_password(db, user.id, user_id, password, ulangi)
    except TidakValid as err:
        return _form(request, "_reset", 422, target=target, sendiri=user_id == user.id, salah=err)
    # Reset akun sendiri mencabut session sendiri juga → ke halaman login
    return Response(status_code=204, headers={"HX-Redirect": "/login"} if user_id == user.id else RELOAD)


@router.post("/{user_id}/aktif")
async def atur_aktif(request: Request, user: CurrentUserDep, db: DbSession, user_id: int,
                     aktif: Annotated[bool, Form()]):
    await _target(db, user_id)
    try:
        await service.atur_aktif(db, user.id, user_id, aktif)
    except TidakValid as err:
        raise HTTPException(status_code=422, detail=err.pesan) from None
    return Response(status_code=204, headers=RELOAD)
