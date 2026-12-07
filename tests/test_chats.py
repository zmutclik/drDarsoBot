"""Live Chats: daftar berprioritas, takeover (bot diam, lepas otomatis), tandai dicek, balasan operator."""
import json

import httpx
import pytest
from sqlalchemy import select, update

from app.bot import simrs
from app.chats import service
from app.core.config import settings
from app.core.database import async_session_factory, db_now_plus
from app.core.dependencies import get_http_client
from app.logs.models import ActivityLog
from app.main import app
from app.webhook.models import Percakapan, Perhatian, Takeover
from app.webhook.tasks import balas_pesan, tutup_takeover_kedaluwarsa
from tests.conftest import htmx_headers, login, make_user

DEV, NOMOR, JID = "info", "6281335217790", "6281335217790@s.whatsapp.net"


@pytest.fixture(autouse=True)
def chats_settings(monkeypatch):
    for k, v in {"GOWA_BASE_URL": "http://gowa.test", "GOWA_BASIC_AUTH": "", "LLM_API_KEY": "",
                 "TAKEOVER_TIMEOUT_MENIT": 30, "DEVICE_LABELS": "info:Info Publik",
                 "KATA_KUNCI_DARURAT": "sesak nafas", "HOTLINE_IGD": ""}.items():
        monkeypatch.setattr(settings, k, v)
    simrs.kosongkan_cache()


class Gowa:
    def __init__(self, status=200):
        self.status, self.kirim = status, []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/send/message":
            self.kirim.append(json.loads(request.content))
            return httpx.Response(self.status, json={"results": {"message_id": f"OUT{len(self.kirim)}"}})
        return httpx.Response(200, json={})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


@pytest.fixture
def gowa():
    g = Gowa()
    c = g.client()
    app.dependency_overrides[get_http_client] = lambda: c
    yield g
    app.dependency_overrides.pop(get_http_client, None)


async def pesan_masuk(teks="halo", nomor=NOMOR, device=DEV, wa_id=None) -> int:
    async with async_session_factory() as db, db.begin():
        p = Percakapan(device_id=device, nomor_wa=nomor, jid=f"{nomor}@s.whatsapp.net", pesan=teks, arah="masuk",
                       pengirim="pasien", wa_message_id=wa_id or f"W{teks}{nomor}")
        db.add(p)
        await db.flush()
        return p.id


async def jalankan_balas(gowa: Gowa, percakapan_id: int) -> None:
    async with gowa.client() as http:
        await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=percakapan_id)


async def masuk(client, username="sari") -> str:
    await make_user(username)
    return await login(client, username)


def form(**extra):
    return {"d": DEV, "n": NOMOR, **extra}


# ---------- Bot & perhatian ----------

async def test_darurat_dan_bot_gagal_jadi_perhatian(gowa):
    await jalankan_balas(gowa, await pesan_masuk("bapak sesak nafas"))
    await jalankan_balas(gowa, await pesan_masuk("jadwal dokter?", nomor="628222"))   # LLM_API_KEY kosong → gagal
    async with async_session_factory() as db:
        ringkasan = {r.nomor_wa: r for r in await service.daftar(db)}
    assert [(p.jenis, p.keterangan) for p in ringkasan[NOMOR].perhatian] == [
        ("darurat", 'Kata kunci: "sesak nafas" · template IGD terkirim')]
    assert [p.jenis for p in ringkasan["628222"].perhatian] == ["bot_gagal"]
    assert ringkasan[NOMOR].kelompok == "perhatian"


async def test_takeover_membuat_bot_diam_kecuali_darurat(client, gowa):
    csrf = await masuk(client)
    await pesan_masuk("halo")
    resp = await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    assert resp.status_code == 200 and "Anda mengambil alih" in resp.text

    await jalankan_balas(gowa, await pesan_masuk("parkir di mana?"))
    assert gowa.kirim == []                                          # bot diam
    await jalankan_balas(gowa, await pesan_masuk("sekarang sesak nafas"))
    assert len(gowa.kirim) == 1 and "IGD" in gowa.kirim[0]["message"]   # darurat tetap dibalas
    async with async_session_factory() as db:
        assert await db.scalar(select(Perhatian.id)) is None        # operator sudah menangani


async def test_ambil_alih_menyelesaikan_perhatian_dan_dicatat(client, gowa):
    csrf = await masuk(client)
    await jalankan_balas(gowa, await pesan_masuk("sesak nafas"))
    await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    async with async_session_factory() as db:
        p = await db.scalar(select(Perhatian))
        log = await db.scalar(select(ActivityLog).where(ActivityLog.aksi != "login"))
    assert p.dicek_at is not None and p.dicek_oleh is not None
    assert (log.aksi, log.detail) == ("takeover", "0813-****-7790 · Info Publik")


async def test_operator_lain_tidak_bisa_ambil_alih_atau_membalas(client, gowa):
    await pesan_masuk()
    budi = await make_user("budi")
    csrf = await masuk(client)
    async with async_session_factory() as db:
        await service.ambil_alih(db, budi.id, DEV, NOMOR)

    resp = await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    assert resp.status_code == 409 and "budi" in resp.text and resp.headers["HX-Retarget"] == "#toast"
    resp = await client.post("/live-chats/kirim", data=form(teks="halo"), headers=htmx_headers(csrf))
    assert resp.status_code == 409 and gowa.kirim == []
    chat = await client.get(f"/live-chats/chat?d={DEV}&n={NOMOR}", headers=htmx_headers())
    assert "budi mengambil alih" in chat.text and 'id="form-balas"' not in chat.text


async def test_operator_membalas_lewat_perangkat_yang_sama(client, gowa):
    csrf = await masuk(client)
    await pesan_masuk("parkir?")
    await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    resp = await client.post("/live-chats/kirim", data=form(teks="  Parkir di timur nggih  "), headers=htmx_headers(csrf))
    assert resp.status_code == 200 and resp.headers["HX-Trigger"] == "percakapan-berubah"
    assert gowa.kirim == [{"phone": JID, "message": "Parkir di timur nggih"}]
    async with async_session_factory() as db:
        keluar = await db.scalar(select(Percakapan).where(Percakapan.pengirim == "operator"))
    assert (keluar.arah, keluar.device_id, keluar.user_id is not None, keluar.wa_message_id) == (
        "keluar", DEV, True, "OUT1")


async def test_kirim_gagal_gowa_tampil_toast(client, gowa):
    gowa.status = 500
    csrf = await masuk(client)
    await pesan_masuk()
    await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    resp = await client.post("/live-chats/kirim", data=form(teks="halo"), headers=htmx_headers(csrf))
    assert resp.status_code == 502 and "WhatsApp" in resp.text
    async with async_session_factory() as db:
        assert await db.scalar(select(Percakapan.id).where(Percakapan.pengirim == "operator")) is None


async def test_kembalikan_ke_bot(client, gowa):
    csrf = await masuk(client)
    await pesan_masuk()
    await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    resp = await client.post("/live-chats/kembalikan", data=form(), headers=htmx_headers(csrf))
    assert "Bot sedang menangani" in resp.text and "Dikembalikan ke bot (oleh sari)" in resp.text
    await jalankan_balas(gowa, await pesan_masuk("lagi"))
    assert len(gowa.kirim) == 1                                     # bot membalas lagi


async def test_takeover_lepas_otomatis_setelah_timeout(client, gowa):
    csrf = await masuk(client)
    await pesan_masuk()
    await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    async with async_session_factory() as db, db.begin():
        await db.execute(update(Takeover).values(aktivitas_terakhir=db_now_plus(-31 * 60)))

    await jalankan_balas(gowa, await pesan_masuk("masih ada orang?"))
    assert len(gowa.kirim) == 1                                     # dianggap lepas walau belum dirapikan
    await tutup_takeover_kedaluwarsa({"db": async_session_factory})
    async with async_session_factory() as db:
        t = await db.scalar(select(Takeover))
    assert t.aktif is None and t.selesai is not None and t.selesai_oleh is None
    # Ambil alih lagi tidak menabrak UNIQUE takeover aktif
    resp = await client.post("/live-chats/ambil-alih", data=form(), headers=htmx_headers(csrf))
    assert resp.status_code == 200


async def test_tandai_sudah_dicek(client, gowa):
    csrf = await masuk(client)
    await jalankan_balas(gowa, await pesan_masuk("sesak nafas"))
    resp = await client.post("/live-chats/tandai-dicek", data=form(), headers=htmx_headers(csrf))
    assert resp.status_code == 200 and "Tandai sudah dicek" not in resp.text
    async with async_session_factory() as db:
        [r] = await service.daftar(db)
        aksi = await db.scalar(select(ActivityLog.aksi).where(ActivityLog.aksi != "login"))
    assert r.kelompok == "bot" and aksi == "tandai_dicek"


# ---------- Tampilan ----------

async def test_halaman_daftar_dan_chat(client, gowa):
    await masuk(client)
    await jalankan_balas(gowa, await pesan_masuk("sesak nafas"))
    await pesan_masuk("halo", nomor="628999")
    resp = await client.get(f"/live-chats?d={DEV}&n={NOMOR}")
    assert resp.status_code == 200
    html = resp.text
    assert html.index("Perlu perhatian") < html.index("Bot menangani")
    assert "0813-3521-7790" in html and "Info Publik" in html and "filter darurat · tanpa LLM" in html
    assert "Ambil alih" in html and "Tandai sudah dicek" in html


async def test_polling_204_bila_tidak_berubah(client):
    await masuk(client)
    await pesan_masuk()
    pertama = await client.get("/live-chats/daftar", headers=htmx_headers())
    versi = pertama.text.split("/live-chats/daftar?v=")[1].split('"')[0]
    assert (await client.get(f"/live-chats/daftar?v={versi}", headers=htmx_headers())).status_code == 204
    await pesan_masuk("baru")
    assert (await client.get(f"/live-chats/daftar?v={versi}", headers=htmx_headers())).status_code == 200

    chat = await client.get(f"/live-chats/chat?d={DEV}&n={NOMOR}", headers=htmx_headers())
    v = chat.text.split("&v=")[1].split('"')[0]
    assert (await client.get(f"/live-chats/chat?d={DEV}&n={NOMOR}&v={v}", headers=htmx_headers())).status_code == 204


async def test_cari_nomor_format_lokal(client):
    await masuk(client)
    await pesan_masuk(nomor="6281335217790")
    await pesan_masuk(nomor="6285700000000")
    resp = await client.get("/live-chats/daftar?q=0813-3521", headers=htmx_headers())
    assert "0813-3521-7790" in resp.text and "0857" not in resp.text


async def test_percakapan_tidak_ada_404(client):
    csrf = await masuk(client)
    resp = await client.post("/live-chats/ambil-alih", data=form(n="62000"), headers=htmx_headers(csrf))
    assert resp.status_code == 404
