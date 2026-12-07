"""Coba Bot: chat simulasi lewat alur bot yang sama, riwayat per sesi, inspektur, cek data, jadikan kasus uji."""
import json

import httpx
import pytest
import yaml
from sqlalchemy import select

from app.bot import simrs
from app.bot.cek import cek_data, cek_guardrail
from app.bot.models import MessageLog
from app.core.config import settings
from app.core.database import async_session_factory
from app.core.dependencies import get_http_client
from app.logs.models import ActivityLog
from app.main import app
from tests.conftest import htmx_headers, login, make_user

SESI = "a" * 16


class Llm:
    """LLM tiruan: daftar message assistant yang dijawab berurutan; mencatat request."""

    def __init__(self, *respons):
        self.respons, self.req = list(respons), []

    def handler(self, request: httpx.Request) -> httpx.Response:
        assert request.url.host == "llm.test", "Coba Bot tidak boleh memanggil GOWA"
        self.req.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": self.respons.pop(0)}], "usage": {"total_tokens": 7}})


@pytest.fixture
def llm(monkeypatch, tmp_path):
    for k, v in {"LLM_BASE_URL": "http://llm.test", "LLM_API_KEY": "k", "SIMRS_MODE": "mock",
                 "KATA_KUNCI_DARURAT": "sesak nafas", "KASUS_UJI_PATH": str(tmp_path / "kasus_uji.yaml")}.items():
        monkeypatch.setattr(settings, k, v)
    simrs.kosongkan_cache()
    palsu = Llm()
    c = httpx.AsyncClient(transport=httpx.MockTransport(palsu.handler))
    app.dependency_overrides[get_http_client] = lambda: c
    yield palsu
    app.dependency_overrides.pop(get_http_client, None)


def tool_call(nama, args):
    return {"role": "assistant", "content": None,
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": nama, "arguments": json.dumps(args)}}]}


async def masuk(client, username="sari"):
    await make_user(username)
    return await login(client, username)


async def test_kirim_simulasi_dicatat_dan_lanjutan_memakai_riwayat(client, llm):
    csrf = await masuk(client)
    llm.respons += [tool_call("get_jadwal_dokter", {"poli": "Anak"}),
                    {"role": "assistant", "content": "Senin: dr. Andi Pratama, Sp.A 08.00–12.00"},
                    {"role": "assistant", "content": "Kamis dr. Rina"}]
    resp = await client.post("/coba-bot/kirim", data={"sesi": SESI, "pesan": "Dokter anak?"}, headers=htmx_headers(csrf))
    assert resp.status_code == 200 and resp.headers["HX-Push-Url"] == f"/coba-bot?sesi={SESI}"
    assert 'get_jadwal_dokter(poli: "Anak")' in resp.text and 'hx-swap-oob="outerHTML"' in resp.text
    assert "✓" in resp.text and "ada di hasil tool" in resp.text                  # cek data
    await client.post("/coba-bot/kirim", data={"sesi": SESI, "pesan": "kalau Kamis?"}, headers=htmx_headers(csrf))

    pesan = [(m["role"], m["content"]) for m in llm.req[-1]["messages"][1:]]
    assert pesan == [("user", "Dokter anak?"), ("assistant", "Senin: dr. Andi Pratama, Sp.A 08.00–12.00"),
                     ("user", "kalau Kamis?")]
    async with async_session_factory() as db:
        logs = list(await db.scalars(select(MessageLog).order_by(MessageLog.id)))
    assert [log.device_id for log in logs] == ["simulasi", "simulasi"] and logs[0].percakapan_id is None

    halaman = await client.get(f"/coba-bot?sesi={SESI}")
    assert "Dokter anak?" in halaman.text and "kalau Kamis?" in halaman.text


async def test_sesi_terpisah_per_user_dan_mulai_ulang(client, llm):
    csrf = await masuk(client)
    llm.respons += [{"role": "assistant", "content": "satu"}, {"role": "assistant", "content": "dua"}]
    await client.post("/coba-bot/kirim", data={"sesi": SESI, "pesan": "halo"}, headers=htmx_headers(csrf))
    await client.post("/coba-bot/kirim", data={"sesi": "b" * 16, "pesan": "baru"}, headers=htmx_headers(csrf))
    assert len(llm.req[-1]["messages"]) == 2                    # sesi baru: tanpa riwayat
    baru = await client.get("/coba-bot")
    assert "halo" not in baru.text                               # tanpa sesi → sesi baru kosong


async def test_darurat_tanpa_llm_dan_sesi_tidak_valid(client, llm):
    csrf = await masuk(client)
    resp = await client.post("/coba-bot/kirim", data={"sesi": SESI, "pesan": "sesak nafas"}, headers=htmx_headers(csrf))
    assert "filter darurat · tanpa LLM" in resp.text and llm.req == []
    resp = await client.post("/coba-bot/kirim", data={"sesi": "../x", "pesan": "a"}, headers=htmx_headers(csrf))
    assert resp.status_code == 400 and resp.headers["HX-Retarget"] == "#toast"


async def test_inspektur_dan_jadikan_kasus_uji(client, llm):
    csrf = await masuk(client)
    llm.respons += [{"role": "assistant", "content": "Jadwal poli anak?"}, tool_call("get_ketersediaan_kamar", {"kelas_kamar": "VIP"}),
                    {"role": "assistant", "content": "VIP tersedia 2 kamar"}]
    await client.post("/coba-bot/kirim", data={"sesi": SESI, "pesan": "halo"}, headers=htmx_headers(csrf))
    await client.post("/coba-bot/kirim", data={"sesi": SESI, "pesan": "Kamar VIP ada?"}, headers=htmx_headers(csrf))
    async with async_session_factory() as db:
        log_id = await db.scalar(select(MessageLog.id).order_by(MessageLog.id.desc()))

    resp = await client.get(f"/coba-bot/proses/{log_id}", headers=htmx_headers())
    assert "SIMRS (mock) /api/kamar/ketersediaan" in resp.text and "cache miss" in resp.text
    assert "Jumlah tersedia Ruang Wijaya Kusuma (2) disebut" in resp.text

    for _ in range(2):
        resp = await client.post(f"/coba-bot/kasus-uji/{log_id}", data={"sesi": SESI}, headers=htmx_headers(csrf))
        assert resp.status_code == 200 and resp.headers["HX-Retarget"] == "#toast"
    kasus = yaml.safe_load(open(settings.KASUS_UJI_PATH, encoding="utf-8"))
    assert [k["id"] for k in kasus] == ["kamar-vip-ada", "kamar-vip-ada-2"]
    assert kasus[0]["pesan"] == "Kamar VIP ada?"
    assert kasus[0]["riwayat"] == [{"role": "user", "teks": "halo"}, {"role": "assistant", "teks": "Jadwal poli anak?"}]
    assert kasus[0]["tools_diharapkan"] == [{"nama": "get_ketersediaan_kamar", "argumen": {"kelas_kamar": "VIP"}}]
    async with async_session_factory() as db:
        assert await db.scalar(select(ActivityLog.aksi).where(ActivityLog.aksi != "login")) == "kasus_uji"


async def test_proses_bukan_simulasi_404(client, llm):
    await masuk(client)
    async with async_session_factory() as db, db.begin():
        db.add(MessageLog(device_id="info", nomor_wa_hash="x", pesan="p", jawaban="j", model="m", tools=[],
                          status="ok", detail_json={}))
    async with async_session_factory() as db:
        log_id = await db.scalar(select(MessageLog.id))
    assert (await client.get(f"/coba-bot/proses/{log_id}", headers=htmx_headers())).status_code == 404


# ---------- Cek data & guardrail ----------

LANGKAH = [{"langkah": "tool", "nama": "get_jadwal_dokter", "hasil": {"jadwal": [
    {"dokter": "dr. Andi Pratama, Sp.A", "poli": "Anak", "hari": "Senin", "jam": "08:00-12:00"}]}}]


def test_cek_data_menangkap_dokter_dan_jam_karangan():
    hasil = cek_data("dr. Andi Pratama Senin 08.00–12.00, dr. Budi Karangan Rabu 13.00", LANGKAH)
    assert [(c.ok, c.teks) for c in hasil] == [
        (True, '"dr. Andi Pratama" ada di hasil tool'),
        (False, '"dr. Budi Karangan" TIDAK ada di hasil tool'),
        (False, "Jam 13:00 tidak ada di hasil tool"),
    ]


def test_cek_guardrail():
    assert all(c.ok for c in cek_guardrail("Mohon diperiksakan ke Poli Anak atau IGD nggih"))
    obat, arahan = cek_guardrail("Minum paracetamol 500 mg saja")
    assert not obat.ok and "paracetamol" in obat.teks and not arahan.ok
