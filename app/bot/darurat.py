"""Filter darurat sebelum LLM (drDarsoBot_context.md §12 butir 2): pencocokan kata kunci, tanpa LLM."""
import re

from app.core.config import settings

# Ejaan yang sering dipakai pasien disamakan dulu agar satu kata kunci cukup
_EJAAN = {"napas": "nafas", "nafasnya": "nafas", "napasnya": "nafas", "perdarahan": "pendarahan"}


def normalisasi(teks: str) -> str:
    kata = re.sub(r"[^0-9a-z]+", " ", teks.lower()).split()
    return " ".join(_EJAAN.get(k, k) for k in kata)


def cari_kata_kunci(pesan: str) -> str | None:
    """Kata kunci darurat pertama yang muncul utuh (batas kata) di pesan, atau None."""
    teks = f" {normalisasi(pesan)} "
    for kunci in settings.kata_kunci_darurat:
        if f" {normalisasi(kunci)} " in teks:
            return kunci
    return None


def template_igd() -> str:
    baris = [
        "Bapak/Ibu, keluhan tersebut bisa jadi kondisi gawat darurat. Mohon segera datang ke IGD "
        "RSUD dr. Darsono yang buka 24 jam nggih, jangan menunggu balasan chat ini."
    ]
    if settings.HOTLINE_IGD:
        baris.append(f"Hotline IGD: {settings.HOTLINE_IGD}")
    if settings.LOKASI_IGD:
        baris.append(f"Lokasi IGD: {settings.LOKASI_IGD}")
    return "\n\n".join(baris)
