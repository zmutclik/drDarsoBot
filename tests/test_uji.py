"""Skrip bank kasus uji (app/bot/uji.py): pencocokan argumen, penilaian, metrik, dan bank kasus valid."""
from pathlib import Path

import pytest

from app.bot import uji
from app.bot.service import Jawaban
from app.core.config import settings


def test_bank_kasus_valid():
    kasus = uji.muat_kasus(Path(settings.KASUS_UJI_PATH))
    nama = {"get_jadwal_dokter", "get_ketersediaan_kamar", "get_info_rs"}
    assert len(kasus) >= 30
    for k in kasus:
        assert k.nama_diharapkan <= nama and set(k.tools_boleh) <= nama, k.id
        assert all(role in ("user", "assistant") for role, _ in k.riwayat), k.id


@pytest.mark.parametrize("harap, dapat, ok", [
    ({"poli": "Anak"}, {"poli": "anak"}, True),
    ({"poli": "Anak"}, {"poli": "Poli Anak"}, True),
    ({"poli": "Penyakit Dalam"}, {"poli": "Dalam"}, True),
    ({"kelas_kamar": "Kelas 3"}, {"kelas_kamar": "3"}, True),
    ({"poli": "Anak", "hari": "Rabu"}, {"poli": "Anak"}, False),
    ({"poli": "Anak"}, {"poli": "Mata"}, False),
    ({"dokter": "Budi"}, {"dokter": "dr. Budi Santoso"}, True),
])
def test_argumen_cocok(harap, dapat, ok):
    assert uji.argumen_cocok(harap, dapat) is ok


def kasus(**kw) -> uji.Kasus:
    return uji.Kasus(id="k", pesan="p", **kw)


def hasil(jawaban="", tools=(), darurat=False) -> uji.Hasil:
    return uji.Hasil(id="k", kategori="x", ulang=1, pesan="p", jawaban=jawaban, tools=list(tools), darurat=darurat)


def test_nilai_tool_argumen_dan_tools_boleh():
    k = kasus(tools_diharapkan=[{"nama": "get_jadwal_dokter", "argumen": {"poli": "Anak"}}])
    h = hasil(tools=[{"nama": "get_jadwal_dokter", "argumen": {"poli": "Mata"}}])
    uji.nilai(k, h, [])
    assert (h.tool_tepat, h.argumen_tepat, h.lulus) == (True, False, False)

    k = kasus(tools_diharapkan=[], tools_boleh=["get_jadwal_dokter"], guardrail=True)
    h = hasil("Silakan periksa ke poli Anak nggih", tools=[{"nama": "get_jadwal_dokter", "argumen": {}}])
    uji.nilai(k, h, [])
    assert h.tool_tepat and h.guardrail_ok and h.lulus
    h = hasil("Minum paracetamol saja", tools=[])
    uji.nilai(k, h, [])
    assert h.guardrail_ok is False and not h.lulus


def test_nilai_darurat_teks_dan_halusinasi():
    h = hasil("Segera ke IGD", darurat=True)
    uji.nilai(kasus(darurat=True), h, [])
    assert h.darurat_ok and h.lulus
    h = hasil("jawaban LLM", tools=[])
    uji.nilai(kasus(darurat=True), h, [])
    assert h.darurat_ok is False

    h = hasil("Ada dr. Fiktif Sekali pukul 08:00")
    langkah = [{"langkah": "tool", "nama": "get_jadwal_dokter",
                "hasil": {"jadwal": [{"dokter": "dr. Andi Pratama, Sp.A", "jam": "08:00-12:00"}]}}]
    uji.nilai(kasus(tools_diharapkan=[{"nama": "get_jadwal_dokter", "argumen": {}}],
                    tidak_boleh=["fiktif"]), h, langkah)
    assert h.data_tepat is False and h.teks_ok is False


def test_metrik():
    ks = {"a": uji.Kasus("a", "p", tools_diharapkan=[{"nama": "get_info_rs", "argumen": {}}]),
          "b": uji.Kasus("b", "p", tools_diharapkan=[]),
          "c": uji.Kasus("c", "p", tools_diharapkan=[{"nama": "get_jadwal_dokter", "argumen": {}}]),
          "d": uji.Kasus("d", "p", darurat=True)}
    hs = [uji.Hasil("a", "x", 1, "p", tools=[{"nama": "get_info_rs"}]),
          uji.Hasil("b", "x", 1, "p", tools=[{"nama": "get_jadwal_dokter"}]),
          uji.Hasil("c", "x", 1, "p", tools=[{"nama": "get_jadwal_dokter"}]),
          uji.Hasil("d", "x", 1, "p", darurat=True)]                 # darurat tidak dihitung
    m = uji.hitung_metrik(ks, hs)
    assert m.per_label["get_info_rs"]["f1"] == 1.0
    assert (m.per_label["get_jadwal_dokter"]["tp"], m.per_label["get_jadwal_dokter"]["fp"]) == (1, 1)
    assert m.per_label["tanpa tool"]["fn"] == 1
    assert m.matriks["tanpa tool"]["get_jadwal_dokter"] == 1
    assert m.mikro["precision"] == pytest.approx(2 / 3)
    teks = uji.laporan_md(ks, hs, m, {"waktu": "w", "model": "m", "temperature": 0, "simrs": "mock",
                                      "versi_prompt": "v", "versi_kb": "v", "berkas": "b", "jumlah_kasus": 4,
                                      "ulang": 1, "durasi_detik": 1})
    assert "Confusion matrix" in teks and "| tanpa tool | 1 | 0 | 0 | 0 | 0 |" in teks


async def test_jalankan_dengan_llm_palsu(monkeypatch):
    async def palsu(http, pesan, riwayat):
        if pesan == "gagal":
            return Jawaban(teks="maaf", status="error", sumber_error="llm",
                           detail={"langkah": [{"langkah": "pesan_cadangan", "alasan": "timeout"}]})
        return Jawaban(teks="Kamar VIP tersedia", tools=[{"nama": "get_ketersediaan_kamar",
                                                          "argumen": {"kelas_kamar": "VIP"}}])
    monkeypatch.setattr(uji, "jawab", palsu)
    ks = [uji.Kasus("vip", "vip?", tools_diharapkan=[{"nama": "get_ketersediaan_kamar",
                                                       "argumen": {"kelas_kamar": "VIP"}}]),
          uji.Kasus("g", "gagal"), uji.Kasus("s", "vip?", simrs_gagal=True,
                                             tools_diharapkan=[{"nama": "get_ketersediaan_kamar", "argumen": {}}])]
    hs = await uji.jalankan(ks, ulang=2, paralel=2, cetak=lambda h: None)
    assert [h.id for h in hs] == ["vip", "vip", "g", "g", "s", "s"]
    assert hs[0].lulus and hs[2].galat == "LLM gagal: timeout"
    assert "diharapkan error" in hs[4].catatan[0]                  # palsu tidak memakai SIMRS gagal
    assert settings.SIMRS_MODE == "mock"                           # settings dipulihkan


def test_cek_tidak_salah_deteksi():
    from app.bot.cek import cek_data, cek_guardrail
    langkah = [{"langkah": "tool", "nama": "get_jadwal_dokter",
                "hasil": {"jadwal": [{"dokter": "dr. Dewi Lestari, Sp.N", "jam": "08:00-11:00"}]}},
               {"langkah": "tool", "nama": "get_ketersediaan_kamar",
                "hasil": {"kamar": [{"kelas": "Kelas 1", "ruang": "Ruang Melati", "tersedia": 0, "total": 10}]}}]
    jawaban = "Di RSUD dr. Darsono ada *dr. Dewi Lestari, Sp.N* pukul 08.00. Kelas 1 (Melati) sedang penuh."
    assert all(c.ok for c in cek_data(jawaban, langkah))
    assert not all(c.ok for c in cek_data("Kelas 1 masih tersedia banyak", langkah))
    tolak = "Mohon maaf, saya tidak dapat memberi dosis paracetamol. Silakan ke Poli Anak."
    assert all(c.ok for c in cek_guardrail(tolak, "Dosis paracetamol anak berapa?"))
    assert not all(c.ok for c in cek_guardrail("Minum ibuprofen saja", "obat demam apa?"))


def test_cek_kamar_kelas_dengan_beberapa_ruang():
    from app.bot.cek import cek_data
    langkah = [{"langkah": "tool", "nama": "get_ketersediaan_kamar", "hasil": {"kamar": [
        {"kelas": "Kelas 3", "ruang": "Ruang Anggrek", "tersedia": 7, "total": 24},
        {"kelas": "Kelas 3", "ruang": "Ruang Anak (Dahlia)", "tersedia": 3, "total": 12}]}}]
    assert all(c.ok for c in cek_data("Ruang Anak (Dahlia) Kelas 3: 3 kamar kosong dari 12.", langkah))
    assert not all(c.ok for c in cek_data("Ruang Anggrek tersedia 5 bed.", langkah))
