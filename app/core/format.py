"""Format tampilan yang dipakai banyak menu (filter Jinja, didaftarkan di core/templating.py)."""
from app.core.config import settings


def _lokal(nomor: str) -> str:
    return "0" + nomor[2:] if nomor.startswith("62") else nomor


def nomor_tampil(nomor: str) -> str:
    """6281335217790 → 0813-3521-7790."""
    n = _lokal(nomor)
    return f"{n[:4]}-{n[4:8]}-{n[8:]}" if len(n) > 8 else n


def nomor_samaran(nomor: str) -> str:
    """6285744102231 → 0857-****-2231 (dashboard & activity log)."""
    n = _lokal(nomor)
    return f"{n[:4]}-****-{n[-4:]}" if len(n) > 8 else "****"


def label_perangkat(device_id: str) -> str:
    return settings.device_labels.get(device_id, device_id)
