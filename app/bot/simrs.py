"""Sumber data jadwal dokter & kamar: mock (data dummy tetap) atau API SIMRS asli, dengan cache di memori.

Cache per proses (drDarsoBot_context.md §4: hilang saat restart tidak masalah). Bila SIMRS gagal, data cache
yang sudah kedaluwarsa tetap dipakai dengan tanda `basi` (§5 "Penanganan gagal").
"""
import time
from dataclasses import dataclass

import httpx

from app.core.config import settings
from app.integrations import simrs as simrs_api
from app.integrations.simrs import ENDPOINT_JADWAL, SimrsError

CACHE_MAKS_ENTRI = 256

# DATA DUMMY: hanya untuk pengembangan & pengujian, bukan data resmi RSUD.
MOCK_JADWAL = [
    {"dokter": "dr. Andi Pratama, Sp.A", "poli": "Anak", "hari": "Senin", "jam": "08:00-12:00"},
    {"dokter": "dr. Andi Pratama, Sp.A", "poli": "Anak", "hari": "Rabu", "jam": "08:00-12:00"},
    {"dokter": "dr. Rina Kusuma, Sp.A", "poli": "Anak", "hari": "Kamis", "jam": "09:00-13:00"},
    {"dokter": "dr. Budi Santoso, Sp.PD", "poli": "Penyakit Dalam", "hari": "Senin", "jam": "08:00-11:00"},
    {"dokter": "dr. Budi Santoso, Sp.PD", "poli": "Penyakit Dalam", "hari": "Jumat", "jam": "07:30-10:00"},
    {"dokter": "dr. Sari Wulandari, Sp.OG", "poli": "Kandungan", "hari": "Selasa", "jam": "08:00-12:00"},
    {"dokter": "dr. Sari Wulandari, Sp.OG", "poli": "Kandungan", "hari": "Sabtu", "jam": "08:00-10:30"},
    {"dokter": "dr. Hendra Wijaya, Sp.B", "poli": "Bedah", "hari": "Rabu", "jam": "10:00-13:00"},
    {"dokter": "dr. Dewi Lestari, Sp.N", "poli": "Saraf", "hari": "Kamis", "jam": "08:00-11:00"},
    {"dokter": "drg. Agus Riyanto", "poli": "Gigi", "hari": "Selasa", "jam": "08:00-12:00"},
    {"dokter": "dr. Maya Anggraini, Sp.M", "poli": "Mata", "hari": "Jumat", "jam": "08:00-10:00"},
]
MOCK_KAMAR = [
    {"kelas": "VIP", "ruang": "Ruang Wijaya Kusuma", "tersedia": 2, "total": 6},
    {"kelas": "Kelas 1", "ruang": "Ruang Melati", "tersedia": 0, "total": 10},
    {"kelas": "Kelas 2", "ruang": "Ruang Mawar", "tersedia": 4, "total": 16},
    {"kelas": "Kelas 3", "ruang": "Ruang Anggrek", "tersedia": 7, "total": 24},
    {"kelas": "Kelas 3", "ruang": "Ruang Anak (Dahlia)", "tersedia": 3, "total": 12},
    {"kelas": "ICU", "ruang": "ICU", "tersedia": 1, "total": 6},
]


@dataclass
class HasilSimrs:
    data: list[dict] | None      # None = gagal dan tidak ada cache
    endpoint: str
    params: dict[str, str]
    sumber: str                  # mock | live
    cache: str                   # hit | miss | basi | gagal
    ms: int
    error: str | None = None


_cache: dict[tuple, tuple[float, list[dict]]] = {}


def kosongkan_cache() -> None:
    _cache.clear()


def _cocok_teks(nilai: str, query: str, buang: tuple[str, ...] = ()) -> bool:
    kata = [k for k in query.casefold().replace(".", " ").replace(",", " ").split() if k not in buang]
    target = nilai.casefold()
    return all(k in target for k in kata)


def _kelas(teks: str) -> str:
    return teks.casefold().replace("kelas", "").replace(" ", "")


def _mock(endpoint: str, params: dict[str, str]) -> list[dict]:
    """Meniru filter API SIMRS asli."""
    if endpoint == ENDPOINT_JADWAL:
        hasil = MOCK_JADWAL
        if poli := params.get("poli"):
            hasil = [j for j in hasil if _cocok_teks(j["poli"], poli, ("poli", "klinik", "spesialis"))]
        if dokter := params.get("dokter"):
            hasil = [j for j in hasil if _cocok_teks(j["dokter"], dokter, ("dr", "dokter", "drg"))]
        if hari := params.get("hari"):
            hasil = [j for j in hasil if j["hari"].casefold() == hari.casefold().replace("'", "")]
        return [dict(j) for j in hasil]
    kelas = params.get("kelas_kamar")
    return [dict(k) for k in MOCK_KAMAR if not kelas or _kelas(k["kelas"]) == _kelas(kelas)]


async def ambil(http: httpx.AsyncClient, endpoint: str, params: dict[str, str]) -> HasilSimrs:
    ttl = settings.CACHE_JADWAL_DETIK if endpoint == ENDPOINT_JADWAL else settings.CACHE_KAMAR_DETIK
    sumber = settings.SIMRS_MODE
    kunci = (sumber, endpoint, tuple(sorted(params.items())))
    mulai = time.monotonic()

    def hasil(data, cache, error=None) -> HasilSimrs:
        return HasilSimrs(data=data, endpoint=endpoint, params=params, sumber=sumber, cache=cache,
                          ms=round((time.monotonic() - mulai) * 1000), error=error)

    tersimpan = _cache.get(kunci)
    if tersimpan and time.monotonic() - tersimpan[0] < ttl:
        return hasil(tersimpan[1], "hit")
    try:
        if sumber == "mock":
            data = _mock(endpoint, params)
        else:
            data = await simrs_api.ambil_list(
                http, base_url=settings.SIMRS_BASE_URL, api_key=settings.SIMRS_API_KEY, endpoint=endpoint,
                params=params, timeout=settings.SIMRS_TIMEOUT,
            )
    except SimrsError as err:
        if tersimpan:
            return hasil(tersimpan[1], "basi", str(err))
        return hasil(None, "gagal", str(err))
    _cache.pop(kunci, None)
    _cache[kunci] = (time.monotonic(), data)
    while len(_cache) > CACHE_MAKS_ENTRI:
        _cache.pop(next(iter(_cache)))           # entri tertua (urutan sisip dict)
    return hasil(data, "miss")
