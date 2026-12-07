import logging

from sqlalchemy import select

from app.devices import service
from app.devices.models import DeviceEvent
from app.integrations import gowa
from app.integrations.gowa import GowaError
from app.jobs.queue import maintenance

log = logging.getLogger(__name__)


async def _keterangan_terputus(ctx: dict, p: service.Perangkat) -> str:
    """State GOWA tidak membedakan HP mati dan logout; is_logged_in yang membedakan."""
    try:
        status = await gowa.status_perangkat(ctx["http"], **service._gowa(device_id=p.id))
    except GowaError:
        return f"Terputus ({p.state or 'status tidak diketahui'})"
    return ("Koneksi terputus: HP mati/offline atau jaringan" if status.get("is_logged_in")
            else "Logout dari HP atau sesi WhatsApp berakhir")


@maintenance
async def pantau_perangkat(ctx: dict) -> None:
    """Catat perubahan status perangkat di GOWA ke device_events (riwayat koneksi & dashboard)."""
    if ctx.get("http") is None:
        return
    try:
        semua = await service.daftar(ctx["http"])
    except GowaError as err:
        log.warning("gowa_tidak_terjangkau", extra={"alasan": str(err)})
        return
    for p in semua:
        event = "terhubung" if p.terhubung else "terputus"
        async with ctx["db"]() as db:
            terakhir = await db.scalar(select(DeviceEvent.event).where(DeviceEvent.device_id == p.id)
                                       .order_by(DeviceEvent.id.desc()).limit(1))
        if terakhir == event:
            continue
        keterangan = "Terhubung (terdeteksi otomatis)" if p.terhubung else await _keterangan_terputus(ctx, p)
        async with ctx["db"]() as db, db.begin():
            await service.catat_bila_berubah(db, p.id, event, keterangan)
