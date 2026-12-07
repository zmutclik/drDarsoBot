"""Dashboard: kartu angka, pesan per hari, pemakaian tool, status perangkat, error terakhir; simulasi tidak dihitung."""
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest
from sqlalchemy import select

from app.auth.models import User
from app.bot.models import MessageLog
from app.core.config import settings
from app.core.database import async_session_factory
from app.core.dependencies import get_http_client
from app.dashboard import service
from app.devices.models import DeviceEvent
from app.main import app
from app.webhook.models import Percakapan, Takeover
from tests.conftest import login, make_user


@pytest.fixture
def gowa(monkeypatch):
    monkeypatch.setattr(settings, "DEVICE_LABELS", "info:Info Publik,igd:Hotline IGD")
    perangkat = [{"id": "info", "state": "logged_in", "jid": "6281100000001@s.whatsapp.net"},
                 {"id": "igd", "state": "disconnected", "jid": ""}]
    c = httpx.AsyncClient(transport=httpx.MockTransport(
        lambda req: httpx.Response(200, json={"results": perangkat})))
    app.dependency_overrides[get_http_client] = lambda: c
    yield
    app.dependency_overrides.pop(get_http_client, None)


def utc(**lalu) -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(**lalu)


def pesan(device="info", arah="masuk", pengirim="pasien", **kw) -> Percakapan:
    return Percakapan(device_id=device, nomor_wa="6285744102231", jid="6285744102231@s.whatsapp.net", pesan="halo",
                      arah=arah, pengirim=pengirim, **kw)


def log(**kw) -> MessageLog:
    data = {"device_id": "info", "nomor_wa_hash": "x" * 64, "pesan": "p", "jawaban": "j", "model": "m",
            "tools": [], "darurat": False, "latency_ms": 2000, "status": "ok", "detail_json": {}}
    return MessageLog(**(data | kw))


async def isi(*baris):
    async with async_session_factory() as db, db.begin():
        db.add_all(baris)
        await db.flush()
    return baris


async def test_ringkasan(client, gowa):
    await make_user("sari")
    async with async_session_factory() as db:
        sari = await db.scalar(select(User).where(User.username == "sari"))
    masuk = await isi(pesan(), pesan(), pesan(device="igd"), pesan(arah="keluar", pengirim="operator", user_id=sari.id),
                      pesan(created_at=utc(days=7, minutes=5)))       # minggu lalu, jam yang sama → pembanding
    await isi(log(tools=[{"nama": "get_jadwal_dokter", "argumen": {}}], percakapan_id=masuk[0].id),
              log(status="error", sumber_error="simrs", percakapan_id=masuk[1].id,
                  tools=[{"nama": "get_ketersediaan_kamar", "argumen": {}}],
                  detail_json={"langkah": [{"langkah": "tool", "nama": "get_ketersediaan_kamar",
                                            "error": "Timeout 5 dtk"}]}),
              log(device_id="igd", darurat=True, latency_ms=100),
              log(device_id="simulasi", status="error", sumber_error="llm"),   # tidak dihitung
              Takeover(device_id="igd", nomor_wa="628", user_id=sari.id))
    await login(client, "sari")
    t = (await client.get("/dashboard")).text
    async with async_session_factory() as db:
        r = await service.ringkasan(db, "hari")
    assert (r.masuk, r.masuk_banding, r.perubahan) == (3, 1, 200)
    assert (r.dijawab_bot, r.dibalas_operator, r.takeover, r.error) == (3, 1, ["sari"], 1)
    assert r.error_per_sumber == {"simrs": 1}
    assert dict(r.tool) == {"get_jadwal_dokter": 1, "get_ketersediaan_kamar": 1, "get_info_rs": 0,
                            "tanpa tool": 0, "filter darurat": 1}
    assert r.per_hari[-1] == (r.per_hari[-1][0], 3, True) and len(r.per_hari) == 7
    assert r.error_terakhir[0]["penyebab"] == "Timeout 5 dtk · get_ketersediaan_kamar"
    assert "+200%" in t and "0857-****-2231" in t and "1 SIMRS" in t and "Timeout 5 dtk" in t
    assert "Info Publik" in t and "Hotline IGD" in t and 'href="/perangkat?d=igd"' in t
    assert "LLM" not in t.split("Error terakhir")[1].split("</table>")[0]   # error simulasi tidak tampil

    async with async_session_factory() as db:
        igd = await service.ringkasan(db, "hari", "igd")
    assert (igd.masuk, igd.dijawab_bot, igd.error, igd.takeover) == (1, 1, 0, ["sari"])


async def test_status_perangkat_terputus_sejak(client, gowa):
    await isi(DeviceEvent(device_id="igd", event="terputus", keterangan="x"), pesan())
    await make_user("sari")
    await login(client, "sari")
    t = (await client.get("/dashboard")).text
    assert "terputus sejak" in t and "pesan terakhir" in t


async def test_gowa_mati_dan_tanpa_data(client):
    def mati(req):
        raise httpx.ConnectError("mati")
    c = httpx.AsyncClient(transport=httpx.MockTransport(mati))
    app.dependency_overrides[get_http_client] = lambda: c
    try:
        await make_user("sari")
        await login(client, "sari")
        resp = await client.get("/dashboard?rentang=30&perangkat=info")
        assert resp.status_code == 200 and "GOWA tidak dapat dihubungi" in resp.text and "Tidak ada error" in resp.text
        assert (await client.get("/dashboard?rentang=ngawur")).status_code == 200
    finally:
        app.dependency_overrides.pop(get_http_client, None)


def test_periode():
    tz = ZoneInfo("Asia/Jakarta")
    p = service.periode("hari", datetime(2026, 12, 11, 10, 45, tzinfo=tz))        # Jumat
    assert p.label_banding == "vs Jumat lalu"
    assert (p.awal, p.akhir) == (datetime(2026, 12, 10, 17, 0), datetime(2026, 12, 11, 3, 45))
    assert (p.banding_awal, p.banding_akhir) == (datetime(2026, 12, 3, 17, 0), datetime(2026, 12, 4, 3, 45))
    p7 = service.periode("7", datetime(2026, 12, 11, 10, 45, tzinfo=tz))
    assert p7.awal == datetime(2026, 12, 4, 17, 0) and p7.banding_awal == datetime(2026, 11, 27, 17, 0)
