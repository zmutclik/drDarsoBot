"""Membaca prompts/system.md dan kb/info_rs.md. Keduanya diedit dari web (menu Prompt & Info RS), jadi dibaca
ulang bila berubah: berlaku untuk pesan berikutnya tanpa restart. Cache per proses berdasarkan mtime & ukuran."""
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.config import settings


@dataclass(frozen=True)
class Berkas:
    isi: str
    versi: str             # 8 karakter awal SHA-256 isi; ditampilkan di Coba Bot dan dicatat di message_log


@dataclass(frozen=True)
class KnowledgeBase:
    topik: dict[str, str]  # heading "## <topik>" → isi bagian
    versi: str


_cache: dict[str, tuple[tuple[int, int], object]] = {}


def _baca(path: str, olah):
    p = Path(path)
    st = p.stat()
    kunci = (st.st_mtime_ns, st.st_size)
    hit = _cache.get(path)
    if hit and hit[0] == kunci:
        return hit[1]
    isi = p.read_text(encoding="utf-8")
    hasil = olah(isi, hashlib.sha256(isi.encode()).hexdigest()[:8])
    _cache[path] = (kunci, hasil)
    return hasil


def system_prompt() -> Berkas:
    return _baca(settings.SYSTEM_PROMPT_PATH, lambda isi, versi: Berkas(isi=isi.strip(), versi=versi))


def parse_kb(isi: str) -> dict[str, str]:
    """Pisah per heading `##`. Komentar HTML dibuang; teks sebelum heading pertama diabaikan."""
    isi = re.sub(r"<!--.*?-->", "", isi, flags=re.S)
    topik: dict[str, str] = {}
    for bagian in re.split(r"^##[ \t]+", isi, flags=re.M)[1:]:
        judul, _, badan = bagian.partition("\n")
        if judul.strip():
            topik[judul.strip()] = badan.strip()
    return topik


def knowledge_base() -> KnowledgeBase:
    return _baca(settings.KB_PATH, lambda isi, versi: KnowledgeBase(topik=parse_kb(isi), versi=versi))
