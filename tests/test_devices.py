"""Perangkat: daftar & status dari GOWA, QR hubungkan, riwayat koneksi, putuskan, tambah, pemantau worker."""
import json

import httpx
import pytest
from sqlalchemy import select

from app.core.config import settings
from app.core.database import async_session_factory
from app.core.dependencies import get_http_client
from app.devices.models import DeviceEvent
from app.devices.tasks import pantau_perangkat
from app.logs.models import ActivityLog
from app.main import app
from tests.conftest import htmx_headers, login, make_user

QR = "scan-qr-b8b5792d-c870-48e2-b85c-b2495b5a3bf3.png"


class Gowa:
    def __init__(self):
        self.devices = {"info": {"id": "info", "display_name": "RSUD", "state": "logged_in",
                                 "jid": "6281100000001:12@s.whatsapp.net"},
                        "igd": {"id": "igd", "display_name": "", "state": "disconnected", "jid": ""}}
        self.logged_in = {"igd": False}
        self.req: list[tuple[str, str]] = []
        self.mati = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.mati:
            raise httpx.ConnectError("mati")
        path, m = request.url.path, request.method
        self.req.append((m, path))
        if (m, path) == ("GET", "/devices"):
            return httpx.Response(200, json={"code": "SUCCESS", "results": list(self.devices.values())})
        if (m, path) == ("POST", "/devices"):
            did = json.loads(request.content)["device_id"]
            self.devices[did] = {"id": did, "display_name": "", "state": "disconnected", "jid": ""}
            return httpx.Response(200, json={"code": "SUCCESS"})
        if m == "GET" and path.endswith("/login"):
            did = path.split("/")[2]
            if self.devices[did]["state"] == "logged_in":
                return httpx.Response(400, json={"code": "ALREADY_LOGGED_IN"})
            return httpx.Response(200, json={"results": {"qr_link": f"http://gowa:3000/statics/qrcode/{QR}", "qr_duration": 30}})
        if m == "POST" and path.endswith("/login/code"):
            self.kode_untuk = request.url.params["phone"]
            if self.devices[path.split("/")[2]]["state"] == "logged_in":
                return httpx.Response(400, json={"code": "ALREADY_LOGGED_IN"})
            return httpx.Response(200, json={"results": {"pair_code": "ABCD1234"}})
        if m == "GET" and path.endswith("/status"):
            did = path.split("/")[2]
            return httpx.Response(200, json={"results": {"is_logged_in": self.logged_in.get(did, True)}})
        if m == "POST" and path.endswith("/logout"):
            self.devices[path.split("/")[2]]["state"] = "disconnected"
            return httpx.Response(200, json={"code": "SUCCESS"})
        if path == f"/statics/qrcode/{QR}":
            return httpx.Response(200, content=b"\x89PNG-qr")
        return httpx.Response(404, json={"code": "NOT_FOUND"})

    def client(self):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def gowa(monkeypatch):
    monkeypatch.setattr(settings, "GOWA_BASE_URL", "http://gowa:3000")
    monkeypatch.setattr(settings, "DEVICE_LABELS", "info:Info Publik,igd:Hotline IGD")
    g = Gowa()
    c = g.client()
    app.dependency_overrides[get_http_client] = lambda: c
    yield g
    app.dependency_overrides.pop(get_http_client, None)


async def masuk(client):
    await make_user("sari")
    return await login(client, "sari")


async def events() -> list[DeviceEvent]:
    async with async_session_factory() as db:
        return list(await db.scalars(select(DeviceEvent).order_by(DeviceEvent.id)))


async def test_daftar_dan_detail(client, gowa):
    await masuk(client)
    resp = await client.get("/perangkat")
    assert resp.status_code == 200
    assert "Info Publik" in resp.text and "Hotline IGD" in resp.text and "0811-0000-0001" in resp.text
    assert "Terhubung" in resp.text and "Putuskan…" in resp.text
    igd = await client.get("/perangkat?d=igd")
    assert "Terputus" in igd.text and "Hubungkan" in igd.text and "Putuskan…" not in igd.text


async def test_gowa_mati_tampil_peringatan(client, gowa):
    await masuk(client)
    gowa.mati = True
    resp = await client.get("/perangkat")
    assert resp.status_code == 200 and "GOWA tidak dapat dihubungi" in resp.text


async def test_hubungkan_qr_lalu_terhubung_dicatat_atas_nama_pengguna(client, gowa):
    csrf = await masuk(client)
    resp = await client.post("/perangkat/hubungkan", data={"d": "igd"}, headers=htmx_headers(csrf))
    assert resp.status_code == 200 and f"/perangkat/qr/{QR}" in resp.text
    sampai = resp.text.split("sampai=")[1].split('"')[0]
    img = await client.get(f"/perangkat/qr/{QR}")
    assert img.content == b"\x89PNG-qr" and img.headers["content-type"] == "image/png"

    assert (await client.get(f"/perangkat/cek-login?d=igd&sampai={sampai}", headers=htmx_headers())).status_code == 204
    gowa.devices["igd"].update(state="logged_in", jid="6281100000002@s.whatsapp.net")
    resp = await client.get(f"/perangkat/cek-login?d=igd&sampai={sampai}", headers=htmx_headers())
    assert resp.headers["HX-Redirect"] == "/perangkat?d=igd"
    [e] = await events()
    assert (e.device_id, e.event, e.user_id is not None) == ("igd", "terhubung", True)
    halaman = await client.get("/perangkat?d=igd")
    assert "Terhubung oleh sari" in halaman.text


async def test_qr_kedaluwarsa_dan_sudah_terhubung(client, gowa):
    csrf = await masuk(client)
    resp = await client.get("/perangkat/cek-login?d=igd&sampai=1", headers=htmx_headers())
    assert "QR kedaluwarsa" in resp.text
    resp = await client.post("/perangkat/hubungkan", data={"d": "info"}, headers=htmx_headers(csrf))
    assert resp.headers["HX-Redirect"] == "/perangkat?d=info"


async def test_qr_nama_tidak_valid_404(client, gowa):
    await masuk(client)
    assert (await client.get("/perangkat/qr/..%2Fsecret.png")).status_code == 404
    assert (await client.get("/perangkat/qr/lain.png")).status_code == 404


async def test_putuskan(client, gowa):
    csrf = await masuk(client)
    resp = await client.post("/perangkat/putuskan", data={"d": "info"}, headers=htmx_headers(csrf))
    assert resp.status_code == 204 and ("POST", "/devices/info/logout") in gowa.req
    [e] = await events()
    assert (e.event, e.keterangan) == ("terputus", "Diputuskan dari web")
    async with async_session_factory() as db:
        assert await db.scalar(select(ActivityLog.aksi).where(ActivityLog.aksi != "login")) == "putuskan_perangkat"


async def test_tambah_perangkat(client, gowa):
    csrf = await masuk(client)
    resp = await client.post("/perangkat/tambah", data={"device_id": "poli"}, headers=htmx_headers(csrf))
    assert resp.headers["HX-Redirect"] == "/perangkat?d=poli" and "poli" in gowa.devices
    for salah in ("Poli Anak", "info", "x"):
        resp = await client.post("/perangkat/tambah", data={"device_id": salah}, headers=htmx_headers(csrf))
        assert resp.status_code == 422 and resp.headers["HX-Retarget"] == "#toast"


async def test_device_id_berspasi_di_url_di_encode(client, gowa):
    csrf = await masuk(client)
    gowa.devices["Dek Gagak"] = {"id": "Dek Gagak", "state": "logged_in", "jid": "628@s.whatsapp.net"}
    await client.post("/perangkat/putuskan", data={"d": "Dek Gagak"}, headers=htmx_headers(csrf))
    assert ("POST", "/devices/Dek Gagak/logout") in gowa.req      # path ter-decode = segmen utuh, bukan terpotong


async def test_pemantau_mencatat_perubahan_saja(gowa):
    ctx = {"db": async_session_factory, "http": gowa.client()}
    await pantau_perangkat(ctx)
    await pantau_perangkat(ctx)                                   # tanpa perubahan → tidak dicatat ulang
    assert [(e.device_id, e.event, e.keterangan) for e in await events()] == [
        ("info", "terhubung", "Terhubung (terdeteksi otomatis)"),
        ("igd", "terputus", "Logout dari HP atau sesi WhatsApp berakhir"),
    ]
    gowa.devices["info"]["state"] = "disconnected"
    await pantau_perangkat(ctx)
    assert (await events())[-1].keterangan == "Koneksi terputus: HP mati/offline atau jaringan"
    gowa.mati = True
    await pantau_perangkat(ctx)                                   # GOWA mati: tidak error


async def test_hubungkan_dengan_kode(client, gowa):
    csrf = await masuk(client)
    halaman = await client.get("/perangkat?d=igd")
    assert "Hubungkan dengan kode" in halaman.text
    resp = await client.post("/perangkat/hubungkan-kode", data={"d": "igd", "nomor": "0812-3456-7890"},
                             headers=htmx_headers(csrf))
    assert resp.status_code == 200 and "ABCD-1234" in resp.text and "0812-3456-7890" in resp.text
    assert gowa.kode_untuk == "6281234567890"                     # nomor dinormalkan ke 62…
    sampai = resp.text.split("sampai=")[1].split("&")[0]
    gowa.devices["igd"]["state"] = "logged_in"
    resp = await client.get(f"/perangkat/cek-login?d=igd&sampai={sampai}&cara=kode", headers=htmx_headers())
    assert resp.headers["HX-Redirect"] == "/perangkat?d=igd"
    [e] = await events()
    assert e.keterangan == "Kode pairing dimasukkan di HP"


async def test_kode_nomor_tidak_valid_dan_sudah_terhubung(client, gowa):
    csrf = await masuk(client)
    resp = await client.post("/perangkat/hubungkan-kode", data={"d": "igd", "nomor": "12"}, headers=htmx_headers(csrf))
    assert resp.status_code == 422 and "tidak valid" in resp.text
    resp = await client.post("/perangkat/hubungkan-kode", data={"d": "info", "nomor": "081234567890"},
                             headers=htmx_headers(csrf))
    assert resp.headers["HX-Redirect"] == "/perangkat?d=info"
    resp = await client.get("/perangkat/cek-login?d=igd&sampai=1&cara=kode", headers=htmx_headers())
    assert "Kode kedaluwarsa" in resp.text
