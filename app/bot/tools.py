"""Tiga tool LLM (drDarsoBot_context.md §6). Daftar tool ditulis di kode, bukan di database."""
import json
from dataclasses import dataclass, field

import httpx

from app.bot import simrs
from app.bot.simrs import HasilSimrs
from app.bot.berkas import knowledge_base
from app.core.config import settings
from app.integrations.simrs import ENDPOINT_JADWAL, ENDPOINT_KAMAR

HARI = ["Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu"]
ARGUMEN_MAX_LENGTH = 100
HASIL_MAKS_BARIS = 50


def definisi(topik_kb: list[str]) -> list[dict]:
    """Skema function calling format OpenAI. Enum topik diambil dari heading `##` kb/info_rs.md saat ini."""
    topik = {"type": "string", "description": "Topik informasi; pilih yang paling sesuai."}
    if topik_kb:
        topik["enum"] = topik_kb
    return [
        {"type": "function", "function": {
            "name": "get_jadwal_dokter",
            "description": "Jadwal praktik dokter rawat jalan (nama dokter, poli, hari, jam). Semua parameter "
                           "opsional; isi hanya yang disebut pasien.",
            "parameters": {"type": "object", "properties": {
                "poli": {"type": "string", "description": "Nama poli/spesialis, mis. Anak, Penyakit Dalam."},
                "dokter": {"type": "string", "description": "Nama (sebagian) dokter."},
                "hari": {"type": "string", "enum": HARI, "description": "Hari praktik."},
            }},
        }},
        {"type": "function", "function": {
            "name": "get_ketersediaan_kamar",
            "description": "Ketersediaan kamar rawat inap saat ini per kelas & ruang (jumlah tersedia dan total).",
            "parameters": {"type": "object", "properties": {
                "kelas_kamar": {"type": "string", "description": "Kelas kamar, mis. VIP, Kelas 1, Kelas 3, ICU."},
            }},
        }},
        {"type": "function", "function": {
            "name": "get_info_rs",
            "description": "Informasi umum RSUD dr. Darsono (profil, jam operasional, layanan, BPJS, lokasi, dll.).",
            "parameters": {"type": "object", "properties": {"topik": topik}, "required": ["topik"]},
        }},
    ]


@dataclass
class HasilTool:
    nama: str
    argumen: dict
    untuk_llm: dict                          # dikirim ke LLM sebagai isi pesan role "tool"
    simrs: HasilSimrs | None = None
    langkah: dict = field(default_factory=dict)


def _argumen(mentah: str | None, kunci: tuple[str, ...]) -> dict[str, str]:
    """Argumen dari LLM: JSON objek; kunci asing dibuang, nilai dibatasi panjangnya."""
    try:
        data = json.loads(mentah or "{}")
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {k: str(v).strip()[:ARGUMEN_MAX_LENGTH] for k, v in data.items() if k in kunci and str(v or "").strip()}


async def _dari_simrs(http: httpx.AsyncClient, nama: str, endpoint: str, args: dict, label: str,
                      arahan_gagal: str) -> HasilTool:
    h = await simrs.ambil(http, endpoint, args)
    if h.data is None:
        isi = {"error": f"Data {label} tidak dapat diambil saat ini. {arahan_gagal}"}
    else:
        isi = {label: h.data[:HASIL_MAKS_BARIS]}
        if not h.data:
            isi["catatan"] = "Tidak ada data yang cocok. Sampaikan belum tersedia, jangan mengarang."
        if h.cache == "basi":
            isi["catatan"] = "Data dari cache terakhir; sampaikan bahwa data mungkin belum terbaru."
    return HasilTool(nama=nama, argumen=args, untuk_llm=isi, simrs=h)


async def jalankan(http: httpx.AsyncClient, nama: str, argumen_json: str | None) -> HasilTool:
    if nama == "get_jadwal_dokter":
        args = _argumen(argumen_json, ("poli", "dokter", "hari"))
        return await _dari_simrs(http, nama, ENDPOINT_JADWAL, args, "jadwal",
                                 "Arahkan pasien menanyakan jadwal ke loket pendaftaran.")
    if nama == "get_ketersediaan_kamar":
        args = _argumen(argumen_json, ("kelas_kamar",))
        return await _dari_simrs(http, nama, ENDPOINT_KAMAR, args, "kamar",
                                 "Arahkan pasien menanyakan kamar ke bagian admisi.")
    if nama == "get_info_rs":
        args = _argumen(argumen_json, ("topik",))
        kb = knowledge_base().topik
        cocok = next((t for t in kb if t.casefold() == args.get("topik", "").casefold()), None)
        if cocok is None:
            isi = {"error": "Topik tidak ditemukan.", "topik_tersedia": list(kb)}
        else:
            isi = {"topik": cocok, "isi": kb[cocok].replace("{HOTLINE_IGD}", settings.HOTLINE_IGD or "-")}
        return HasilTool(nama=nama, argumen=args, untuk_llm=isi)
    return HasilTool(nama=nama, argumen={}, untuk_llm={"error": f"Tool {nama!r} tidak dikenal."})
