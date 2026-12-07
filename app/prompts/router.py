from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.database import DbSession
from app.core.templating import templates
from app.prompts import service
from app.prompts.service import BERKAS, Konflik, TidakDitemukan, TidakValid

# Prompt & Info RS (drDarsoBot_context.md §7 menu 2, prototype wireframe/prototype/prompt.html).
# Aksi simpan/pulihkan menjawab fragment hx-swap-oob (panel editor + daftar cadangan + toast).
router = APIRouter(prefix="/prompt", tags=["prompts"], dependencies=[Depends(require_csrf)])


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession):
    semua = [await service.keadaan(db, k) for k in BERKAS]
    return templates.TemplateResponse(request=request, name="prompts/index.html", context={"user": user, "semua": semua})


async def _jawab(request: Request, db, berkas: str, pesan: str, *, isi: str | None = None, salah=None,
                 status_code: int = 200):
    k = await service.keadaan(db, berkas)
    return templates.TemplateResponse(
        request=request, name="prompts/_aksi.html", status_code=status_code,
        context={"k": k, "isi": k.isi if isi is None else isi, "salah": salah or [], "pesan": pesan},
    )


@router.post("/simpan")
async def simpan(request: Request, user: CurrentUserDep, db: DbSession,
                 berkas: Annotated[str, Form(max_length=20)], versi: Annotated[str, Form(max_length=8)],
                 isi: Annotated[str, Form(max_length=service.ISI_MAX_LENGTH * 2)] = ""):
    if berkas not in BERKAS:
        raise HTTPException(status_code=404)
    try:
        berubah = await service.simpan(db, user.id, berkas, isi, versi)
    except TidakValid as err:
        # Teks yang diketik pengguna dikembalikan apa adanya bersama pesan kesalahan
        return await _jawab(request, db, berkas, "Belum disimpan.", isi=isi, salah=err.pesan, status_code=422)
    except Konflik as err:
        raise HTTPException(status_code=409, detail=str(err)) from None
    nama = service.path(berkas).name
    return await _jawab(request, db, berkas, f"{nama} disimpan. Berlaku untuk pesan berikutnya." if berubah
                        else "Tidak ada perubahan.")


@router.get("/cadangan/{riwayat_id}")
async def lihat(request: Request, user: CurrentUserDep, db: DbSession, riwayat_id: int):
    try:
        r, isi = await service.lihat(db, riwayat_id)
    except TidakDitemukan:
        raise HTTPException(status_code=404, detail="Cadangan tidak ditemukan.") from None
    return templates.TemplateResponse(request=request, name="prompts/_lihat.html", context={"r": r, "isi": isi})


@router.post("/cadangan/{riwayat_id}/pulihkan")
async def pulihkan(request: Request, user: CurrentUserDep, db: DbSession, riwayat_id: int):
    try:
        berkas = await service.pulihkan(db, user.id, riwayat_id)
    except TidakDitemukan:
        raise HTTPException(status_code=404, detail="Cadangan tidak ditemukan.") from None
    return await _jawab(request, db, berkas, f"{service.path(berkas).name} dipulihkan. Isi sebelumnya dicadangkan.")
