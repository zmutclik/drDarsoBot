from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.auth.dependencies import CurrentUserDep, require_csrf
from app.core.config import settings
from app.core.database import DbSession
from app.core.templating import templates
from app.logs import service

# Log (drDarsoBot_context.md §7 menu 5, prototype wireframe/prototype/log.html). Hanya baca: tidak ada aksi tulis.
router = APIRouter(prefix="/log", tags=["logs"], dependencies=[Depends(require_csrf)])


def _tanggal(teks: str) -> date | None:
    try:
        return date.fromisoformat(teks) if teks else None
    except ValueError:
        return None


@router.get("")
async def index(request: Request, user: CurrentUserDep, db: DbSession,
                tab: str = "pesan", tanggal: Annotated[str, Query(max_length=10)] = "",
                perangkat: Annotated[str, Query(max_length=100)] = "",
                status: Annotated[str, Query(max_length=10)] = "",
                tool: Annotated[str, Query(max_length=60)] = "", hal: Annotated[int, Query(ge=1)] = 1):
    tab = "aktivitas" if tab == "aktivitas" else "pesan"
    f = service.Filter(tanggal=_tanggal(tanggal), perangkat=perangkat, status=status, tool=tool)
    jumlah_pesan, jumlah_aktivitas = await service.jumlah(db)
    ctx = {"user": user, "tab": tab, "f": f, "jumlah_pesan": jumlah_pesan, "jumlah_aktivitas": jumlah_aktivitas,
           "retensi": settings.LOG_RETENSI_HARI}
    if tab == "pesan":
        ctx |= {"hasil": await service.log_pesan(db, f, hal), "semua_perangkat": await service.perangkat_di_log(db),
                "semua_tool": service.nama_tool(), "tool_khusus": service.TOOL_KHUSUS,
                "tampil_tool": service.tampil_tool,
                "q": {"tanggal": tanggal, "perangkat": perangkat, "status": status, "tool": tool}}
    else:
        ctx |= {"hasil": await service.log_aktivitas(db, hal), "label_aksi": service.LABEL_AKSI, "q": {}}
    return templates.TemplateResponse(request=request, name="logs/index.html", context=ctx)
