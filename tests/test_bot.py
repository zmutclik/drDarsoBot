"""Alur bot tahap 2: filter darurat, LLM + 3 tool (function calling), mock/live SIMRS + cache, pesan cadangan."""
import json

import httpx
import pytest
from sqlalchemy import select

from app.bot import simrs, tools
from app.bot.berkas import parse_kb
from app.bot.darurat import cari_kata_kunci
from app.bot.models import MessageLog
from app.bot.service import format_whatsapp, jawab, pesan_cadangan
from app.core.config import settings
from app.core.database import async_session_factory
from app.integrations.simrs import ENDPOINT_JADWAL, ENDPOINT_KAMAR
from app.webhook.models import Percakapan
from app.webhook.tasks import balas_pesan

KB = """<!-- komentar dibuang -->
Teks sebelum heading diabaikan.

## Profil

RSUD contoh.

## IGD

Buka 24 jam. Hotline: {HOTLINE_IGD}.
"""


@pytest.fixture(autouse=True)
def bot_settings(monkeypatch, tmp_path):
    kb = tmp_path / "info_rs.md"
    kb.write_text(KB, encoding="utf-8")
    for k, v in {
        "LLM_BASE_URL": "http://llm.test/v1", "LLM_API_KEY": "kunci-llm", "LLM_MODEL": "model-uji",
        "SIMRS_MODE": "mock", "SIMRS_BASE_URL": "http://simrs.test", "SIMRS_API_KEY": "kunci-simrs",
        "CACHE_JADWAL_DETIK": 300, "CACHE_KAMAR_DETIK": 120, "HOTLINE_IGD": "0357-000111", "LOKASI_IGD": "",
        "KATA_KUNCI_DARURAT": "sesak nafas,nyeri dada hebat,pendarahan", "KB_PATH": str(kb),
        "GOWA_BASE_URL": "http://gowa.test", "GOWA_BASIC_AUTH": "", "RIWAYAT_N_PESAN": 10,
    }.items():
        monkeypatch.setattr(settings, k, v)
    simrs.kosongkan_cache()
    yield
    simrs.kosongkan_cache()


def tc(nama: str, args: dict, id_: str = "c1") -> dict:
    return {"id": id_, "type": "function", "function": {"name": nama, "arguments": json.dumps(args)}}


def minta_tool(*calls: dict) -> dict:
    return {"role": "assistant", "content": None, "tool_calls": list(calls)}


def teks(isi: str) -> dict:
    return {"role": "assistant", "content": isi}


class Palsu:
    """Server LLM/SIMRS/GOWA tiruan lewat httpx.MockTransport. llm: daftar message, atau int = status HTTP."""

    def __init__(self, llm=(), simrs_status=200, simrs_data=None):
        self.llm = list(llm)
        self.simrs_status, self.simrs_data = simrs_status, simrs_data
        self.llm_req: list[dict] = []
        self.simrs_req: list[httpx.Request] = []
        self.gowa_req: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "llm.test":
            self.llm_req.append(json.loads(request.content))
            item = self.llm.pop(0)
            if isinstance(item, int):
                return httpx.Response(item, json={"error": "x"})
            return httpx.Response(200, json={"choices": [{"message": item}], "usage": {"total_tokens": 10}})
        if host == "simrs.test":
            self.simrs_req.append(request)
            return httpx.Response(self.simrs_status, json={"data": self.simrs_data or []})
        if host == "gowa.test":
            if request.url.path == "/send/message":
                self.gowa_req.append(json.loads(request.content))
            return httpx.Response(200, json={"results": {"message_id": "OUT1"}})
        raise AssertionError(f"host tak terduga: {host}")

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))


def isi_tool(req: dict) -> list[dict]:
    return [json.loads(m["content"]) for m in req["messages"] if m["role"] == "tool"]


# ---------- Filter darurat ----------

@pytest.mark.parametrize("pesan,kunci", [
    ("Ibu saya SESAK   NAPAS sejak tadi!!", "sesak nafas"),
    ("ada perdarahan banyak", "pendarahan"),
    ("Nyeri dada hebat, gimana?", "nyeri dada hebat"),
    ("nafas saya sudah lega", None),
    ("sesak nafasan", None),                     # harus kata utuh
])
def test_kata_kunci_darurat(pesan, kunci):
    assert cari_kata_kunci(pesan) == kunci


async def test_darurat_dijawab_template_tanpa_llm():
    palsu = Palsu()
    async with palsu.client() as http:
        j = await jawab(http, "anak saya sesak napas", [])
    assert j.darurat and j.status == "ok" and "IGD" in j.teks and "0357-000111" in j.teks
    assert palsu.llm_req == []


# ---------- LLM + tool ----------

async def test_jadwal_dokter_lewat_tool_lalu_jawaban():
    palsu = Palsu(llm=[minta_tool(tc("get_jadwal_dokter", {"poli": "Anak"})), teks("**Poli Anak**: dr. Andi")])
    async with palsu.client() as http:
        j = await jawab(http, "Dokter anak praktik kapan?", [])

    assert (j.status, j.teks, j.tokens) == ("ok", "*Poli Anak*: dr. Andi", 20)
    assert j.tools == [{"nama": "get_jadwal_dokter", "argumen": {"poli": "Anak"}}]
    pertama, kedua = palsu.llm_req
    assert pertama["model"] == "model-uji" and pertama["messages"][0]["role"] == "system"
    assert "Hari ini" in pertama["messages"][0]["content"]
    nama_tools = [t["function"]["name"] for t in pertama["tools"]]
    assert nama_tools == ["get_jadwal_dokter", "get_ketersediaan_kamar", "get_info_rs"]
    topik = pertama["tools"][2]["function"]["parameters"]["properties"]["topik"]
    assert topik["enum"] == ["Profil", "IGD"]                    # dari heading KB saat ini
    # Hasil tool dikirim balik dengan tool_call_id yang sama; datanya hanya poli Anak
    tool_msg = next(m for m in kedua["messages"] if m["role"] == "tool")
    assert tool_msg["tool_call_id"] == "c1"
    [hasil] = isi_tool(kedua)
    assert {r["poli"] for r in hasil["jadwal"]} == {"Anak"} and len(hasil["jadwal"]) == 3
    assert [s["langkah"] for s in j.detail["langkah"]] == ["filter_darurat", "llm", "tool", "llm"]


async def test_dua_tool_sekaligus():
    palsu = Palsu(llm=[
        minta_tool(tc("get_jadwal_dokter", {"poli": "Kandungan"}, "a"), tc("get_ketersediaan_kamar", {"kelas_kamar": "VIP"}, "b")),
        teks("ok"),
    ])
    async with palsu.client() as http:
        j = await jawab(http, "Jadwal dokter kandungan dan kamar VIP?", [])
    assert [t["nama"] for t in j.tools] == ["get_jadwal_dokter", "get_ketersediaan_kamar"]
    jadwal, kamar = isi_tool(palsu.llm_req[1])
    assert {r["poli"] for r in jadwal["jadwal"]} == {"Kandungan"}
    assert [r["kelas"] for r in kamar["kamar"]] == ["VIP"]


async def test_riwayat_ikut_dikirim_untuk_pertanyaan_lanjutan():
    palsu = Palsu(llm=[teks("Kamis: dr. Rina")])
    riwayat = [("user", "Jadwal poli anak?"), ("assistant", "Senin & Rabu dr. Andi")]
    async with palsu.client() as http:
        await jawab(http, "kalau Kamis?", riwayat)
    pesan = [(m["role"], m["content"]) for m in palsu.llm_req[0]["messages"][1:]]
    assert pesan == [*riwayat, ("user", "kalau Kamis?")]


async def test_panggilan_terakhir_tanpa_tools():
    palsu = Palsu(llm=[minta_tool(tc("get_info_rs", {"topik": "Profil"})),
                       minta_tool(tc("get_info_rs", {"topik": "IGD"})), teks("selesai")])
    async with palsu.client() as http:
        j = await jawab(http, "info", [])
    assert j.teks == "selesai"
    assert ["tools" in r for r in palsu.llm_req] == [True, True, False]


async def test_argumen_tool_rusak_tidak_membuat_error():
    palsu = Palsu(llm=[minta_tool({"id": "x", "type": "function",
                                   "function": {"name": "get_ketersediaan_kamar", "arguments": "{bukan json"}}),
                       teks("ok")])
    async with palsu.client() as http:
        j = await jawab(http, "kamar?", [])
    assert j.tools == [{"nama": "get_ketersediaan_kamar", "argumen": {}}]
    [hasil] = isi_tool(palsu.llm_req[1])
    assert len(hasil["kamar"]) == len(simrs.MOCK_KAMAR)


# ---------- Pesan cadangan ----------

@pytest.mark.parametrize("respons", [[500], [teks("")], [{"tidak": "valid"}]])
async def test_llm_gagal_kirim_pesan_cadangan(respons):
    palsu = Palsu(llm=respons)
    async with palsu.client() as http:
        j = await jawab(http, "Jam besuk kapan?", [])
    assert (j.teks, j.status, j.sumber_error) == (pesan_cadangan(), "error", "llm")
    assert "0357-000111" in j.teks


async def test_tanpa_api_key_langsung_cadangan(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_KEY", "")
    palsu = Palsu()
    async with palsu.client() as http:
        j = await jawab(http, "halo", [])
    assert j.status == "error" and palsu.llm_req == []


# ---------- SIMRS: mock, live, cache ----------

@pytest.mark.parametrize("params,jumlah", [
    ({"poli": "poli anak"}, 3), ({"poli": "dalam"}, 2), ({"dokter": "dr. Budi"}, 2),
    ({"hari": "Jum'at"}, 2), ({"poli": "Anak", "hari": "Senin"}, 1), ({"poli": "Jantung"}, 0),
])
async def test_mock_jadwal_meniru_filter_api(params, jumlah):
    async with httpx.AsyncClient() as http:
        h = await simrs.ambil(http, ENDPOINT_JADWAL, params)
    assert (h.sumber, h.cache, len(h.data)) == ("mock", "miss", jumlah)


@pytest.mark.parametrize("kelas,hasil", [("1", ["Kelas 1"]), ("kelas 3", ["Kelas 3", "Kelas 3"]), ("vip", ["VIP"])])
async def test_mock_kamar_per_kelas(kelas, hasil):
    async with httpx.AsyncClient() as http:
        h = await simrs.ambil(http, ENDPOINT_KAMAR, {"kelas_kamar": kelas})
    assert [k["kelas"] for k in h.data] == hasil


async def test_cache_hit_dalam_ttl():
    async with httpx.AsyncClient() as http:
        assert (await simrs.ambil(http, ENDPOINT_KAMAR, {})).cache == "miss"
        assert (await simrs.ambil(http, ENDPOINT_KAMAR, {})).cache == "hit"
        assert (await simrs.ambil(http, ENDPOINT_KAMAR, {"kelas_kamar": "VIP"})).cache == "miss"


async def test_simrs_live_header_dan_parameter(monkeypatch):
    monkeypatch.setattr(settings, "SIMRS_MODE", "live")
    data = [{"dokter": "dr. Asli", "poli": "Anak", "hari": "Senin", "jam": "08:00-10:00"}]
    palsu = Palsu(simrs_data=data)
    async with palsu.client() as http:
        h = await simrs.ambil(http, ENDPOINT_JADWAL, {"poli": "Anak"})
    assert (h.sumber, h.data) == ("live", data)
    [req] = palsu.simrs_req
    assert req.url.path == "/api/jadwal-dokter" and req.url.params["poli"] == "Anak"
    assert req.headers["X-API-KEY"] == "kunci-simrs"


async def test_simrs_gagal_pakai_cache_basi(monkeypatch):
    monkeypatch.setattr(settings, "SIMRS_MODE", "live")
    monkeypatch.setattr(settings, "CACHE_KAMAR_DETIK", 0)              # cache langsung kedaluwarsa
    data = [{"kelas": "VIP", "ruang": "A", "tersedia": 1, "total": 2}]
    palsu = Palsu(simrs_data=data, llm=[minta_tool(tc("get_ketersediaan_kamar", {})), teks("VIP 1 kamar")])
    async with palsu.client() as http:
        await simrs.ambil(http, ENDPOINT_KAMAR, {})
        palsu.simrs_status = 503
        j = await jawab(http, "kamar kosong?", [])
    assert (j.status, j.sumber_error) == ("cache", None)
    [hasil] = isi_tool(palsu.llm_req[1])
    assert hasil["kamar"] == data and "belum terbaru" in hasil["catatan"]


async def test_simrs_gagal_tanpa_cache_arahkan_ke_loket(monkeypatch):
    monkeypatch.setattr(settings, "SIMRS_MODE", "live")
    palsu = Palsu(simrs_status=503, llm=[minta_tool(tc("get_jadwal_dokter", {"poli": "Anak"})), teks("maaf")])
    async with palsu.client() as http:
        j = await jawab(http, "jadwal anak?", [])
    assert (j.status, j.sumber_error) == ("error", "simrs")
    [hasil] = isi_tool(palsu.llm_req[1])
    assert "loket pendaftaran" in hasil["error"]


# ---------- KB & format ----------

def test_parse_kb():
    assert parse_kb(KB) == {"Profil": "RSUD contoh.", "IGD": "Buka 24 jam. Hotline: {HOTLINE_IGD}."}


async def test_get_info_rs():
    async with httpx.AsyncClient() as http:
        ada = await tools.jalankan(http, "get_info_rs", '{"topik": "igd"}')
        tidak = await tools.jalankan(http, "get_info_rs", '{"topik": "Parkir"}')
    assert ada.untuk_llm == {"topik": "IGD", "isi": "Buka 24 jam. Hotline: 0357-000111."}
    assert tidak.untuk_llm["topik_tersedia"] == ["Profil", "IGD"]


async def test_kb_dibaca_ulang_setelah_diedit(tmp_path):
    with open(settings.KB_PATH, "a", encoding="utf-8") as f:
        f.write("\n## Parkir\n\nGratis dan luas.\n")
    async with httpx.AsyncClient() as http:
        h = await tools.jalankan(http, "get_info_rs", '{"topik": "Parkir"}')
    assert h.untuk_llm["isi"] == "Gratis dan luas."


def test_format_whatsapp():
    assert format_whatsapp("## Jadwal\n**dr. A** dan __catatan__") == "Jadwal\n*dr. A* dan _catatan_"


# ---------- Integrasi dengan job balasan WhatsApp ----------

async def test_job_balasan_memakai_riwayat_dan_mencatat_log():
    async with async_session_factory() as db, db.begin():
        rows = [
            Percakapan(device_id="info", nomor_wa="628111", jid="628111@s.whatsapp.net", pesan="Jadwal poli anak?",
                       arah="masuk", pengirim="pasien", wa_message_id="M1"),
            Percakapan(device_id="info", nomor_wa="628111", jid="628111@s.whatsapp.net", pesan="Senin dr. Andi",
                       arah="keluar", pengirim="bot"),
            Percakapan(device_id="igd", nomor_wa="628111", jid="628111@s.whatsapp.net", pesan="perangkat lain",
                       arah="masuk", pengirim="pasien", wa_message_id="M2"),
            Percakapan(device_id="info", nomor_wa="628111", jid="628111@s.whatsapp.net", pesan="kalau Kamis?",
                       arah="masuk", pengirim="pasien", wa_message_id="M3"),
        ]
        db.add_all(rows)
        await db.flush()
        masuk_id = rows[-1].id

    palsu = Palsu(llm=[minta_tool(tc("get_jadwal_dokter", {"poli": "Anak", "hari": "Kamis"})), teks("Kamis dr. Rina")])
    async with palsu.client() as http:
        await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=masuk_id)

    pesan = [(m["role"], m["content"]) for m in palsu.llm_req[0]["messages"][1:]]
    assert pesan == [("user", "Jadwal poli anak?"), ("assistant", "Senin dr. Andi"), ("user", "kalau Kamis?")]
    assert palsu.gowa_req == [{"phone": "628111@s.whatsapp.net", "message": "Kamis dr. Rina"}]
    async with async_session_factory() as db:
        [log] = list(await db.scalars(select(MessageLog)))
        keluar = await db.scalar(select(Percakapan).where(Percakapan.balasan_untuk_id == masuk_id))
    assert (log.percakapan_id, log.status, log.model, log.tokens) == (keluar.id, "ok", "model-uji", 20)
    assert log.tools == [{"nama": "get_jadwal_dokter", "argumen": {"poli": "Anak", "hari": "Kamis"}}]
    assert log.detail_json["versi_prompt"] and log.detail_json["langkah"][2]["cache"] == "miss"
