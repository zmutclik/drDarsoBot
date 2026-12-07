"""Log: Log Pesan (filter, halaman) & Log Aktivitas (hanya baca), catat login, retensi."""
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app.bot.models import MessageLog
from app.core.config import settings
from app.core.database import async_session_factory
from app.logs import service
from app.logs.models import ActivityLog
from app.logs.tasks import hapus_log_lama
from tests.conftest import login, make_user


def log(**kw) -> MessageLog:
    data = {"device_id": "info", "nomor_wa_hash": "a91f" + "0" * 60, "pesan": "Jam besuk?", "jawaban": "Jam 16.00",
            "model": "m", "tools": [], "darurat": False, "latency_ms": 1800, "status": "ok", "detail_json": {}}
    return MessageLog(**(data | kw))


async def isi(*baris):
    async with async_session_factory() as db, db.begin():
        db.add_all(baris)


async def masuk(client):
    await make_user("sari")
    return await login(client, "sari")


async def test_log_pesan_dan_filter(client, monkeypatch):
    monkeypatch.setattr(settings, "DEVICE_LABELS", "info:Info Publik,igd:Hotline IGD")
    await isi(log(tools=[{"nama": "get_info_rs", "argumen": {"topik": "Jam Besuk"}}]),
              log(device_id="igd", pesan="Sesak nafas", darurat=True, latency_ms=100),
              log(pesan="Kamar VIP?", status="error", sumber_error="simrs",
                  tools=[{"nama": "get_ketersediaan_kamar", "argumen": {"kelas": "VIP"}}]),
              log(device_id="simulasi", pesan="uji coba"))
    await masuk(client)
    resp = await client.get("/log")
    assert resp.status_code == 200
    t = resp.text
    assert 'get_info_rs(&#34;Jam Besuk&#34;)' in t or 'get_info_rs("Jam Besuk")' in t
    assert "filter darurat" in t and "#a91f" in t and "1,8 dtk" in t and "Error · SIMRS" in t
    assert "Hotline IGD" in t and "Simulasi" in t and "Menampilkan 1–4 dari 4" in t

    async def baris(**q):
        r = await client.get("/log", params=q)
        return r.text.count("<tr><td class=\"mono\">")
    assert await baris(perangkat="igd") == 1
    assert await baris(status="error") == 1
    assert await baris(tool="get_ketersediaan_kamar") == 1
    assert await baris(tool="darurat") == 1
    assert await baris(tool="tanpa") == 1
    assert await baris(tanggal="2001-01-01") == 0
    assert await baris(tanggal="2026-13-45") == 4                # diabaikan, bukan 500


async def test_halaman():
    h = service.Halaman(baris=[], total=1520, halaman=6)
    assert h.jumlah_halaman == 31 and (h.dari, h.sampai) == (251, 300)
    assert h.nomor_halaman() == [1, None, 4, 5, 6, 7, 8, None, 31]


async def test_paging_log_pesan(client):
    await isi(*[log(pesan=f"p{i}") for i in range(service.PER_HALAMAN + 3)])
    await masuk(client)
    r = await client.get("/log", params={"hal": 2})
    assert "Menampilkan 51–53 dari 53" in r.text
    r = await client.get("/log", params={"hal": 99})                # di luar jangkauan → halaman terakhir
    assert "Menampilkan 51–53 dari 53" in r.text


async def test_login_tercatat_dan_tab_aktivitas(client):
    await masuk(client)
    r = await client.get("/log?tab=aktivitas")
    assert r.status_code == 200 and "<b>Login</b>" in r.text and "sari" in r.text and "dari " in r.text
    assert "hanya baca" in r.text and "hapus" not in r.text.lower().replace("hapus filter", "")


async def test_retensi(monkeypatch):
    await isi(log(pesan="lama"), log(pesan="baru"), ActivityLog(aksi="login", detail="lama"))
    async with async_session_factory() as db, db.begin():
        await db.execute(update(MessageLog).where(MessageLog.pesan == "lama")
                         .values(created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=40)))
        await db.execute(update(ActivityLog).values(created_at=datetime.now(UTC).replace(tzinfo=None) - timedelta(days=40)))
    ctx = {"db": async_session_factory}
    await hapus_log_lama(ctx)                                     # 0 = tidak pernah dihapus
    async with async_session_factory() as db:
        assert await db.scalar(select(func.count()).select_from(MessageLog)) == 2
    monkeypatch.setattr(settings, "LOG_RETENSI_HARI", 30)
    await hapus_log_lama(ctx)
    async with async_session_factory() as db:
        assert list(await db.scalars(select(MessageLog.pesan))) == ["baru"]
        assert await db.scalar(select(func.count()).select_from(ActivityLog)) == 0
