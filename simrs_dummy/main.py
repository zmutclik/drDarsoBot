"""API SIMRS DUMMY: layanan HTTP terpisah yang meniru kontrak API SIMRS (drDarsoBot_context.md §6).

Seluruh data di data.json adalah karangan, bukan data resmi RSUD. Dipakai agar jalur SIMRS_MODE=live
(HTTP, X-API-KEY, timeout, error) dapat dijalankan dan diuji selama API SIMRS asli belum tersedia.

    SIMRS_DUMMY_API_KEY=kunci-dummy uv run uvicorn simrs_dummy.main:app --port 8038

Lalu di .env drDarsoBot: SIMRS_MODE=live, SIMRS_BASE_URL=http://127.0.0.1:8038, SIMRS_API_KEY=kunci-dummy
data.json dibaca ulang di setiap permintaan, jadi jumlah kamar bisa diubah saat demo.
"""
import json
import os
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException

BERKAS = Path(__file__).with_name("data.json")


def cek_kunci(x_api_key: Annotated[str, Header()] = "") -> None:
    kunci = os.environ.get("SIMRS_DUMMY_API_KEY", "")
    if not kunci or not secrets.compare_digest(x_api_key.encode(), kunci.encode()):   # kosong = tolak semua
        raise HTTPException(status_code=401, detail="API key tidak valid.")


app = FastAPI(title="SIMRS Dummy", dependencies=[Depends(cek_kunci)])


def _data(bagian: str) -> list[dict]:
    return json.loads(BERKAS.read_text(encoding="utf-8"))[bagian]


def _memuat(nilai: str, query: str, buang: tuple[str, ...]) -> bool:
    kata = [k for k in query.casefold().replace(".", " ").replace(",", " ").split() if k not in buang]
    return all(k in nilai.casefold() for k in kata)


def _kelas(teks: str) -> str:
    return teks.casefold().replace("kelas", "").replace(" ", "")


@app.get("/api/jadwal-dokter")
def jadwal_dokter(poli: str = "", dokter: str = "", hari: str = "") -> dict:
    return {"data": [
        j for j in _data("jadwal")
        if _memuat(j["poli"], poli, ("poli", "klinik", "spesialis"))
        and _memuat(j["dokter"], dokter, ("dr", "dokter", "drg"))
        and (not hari or j["hari"].casefold() == hari.casefold().replace("'", ""))
    ]}


@app.get("/api/kamar/ketersediaan")
def ketersediaan_kamar(kelas_kamar: str = "") -> dict:
    return {"data": [k for k in _data("kamar") if not kelas_kamar or _kelas(k["kelas"]) == _kelas(kelas_kamar)]}
