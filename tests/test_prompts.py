"""Prompt & Info RS: simpan dengan cadangan & cek versi, validasi, lihat/pulihkan cadangan, dibaca ulang bot."""
import re
from pathlib import Path

import pytest
from sqlalchemy import select

from app.bot.berkas import knowledge_base, system_prompt
from app.core.config import settings
from app.core.database import async_session_factory
from app.logs.models import ActivityLog
from app.prompts.models import RiwayatBerkas
from app.prompts.service import versi
from tests.conftest import htmx_headers, login, make_user

SYSTEM = "# Persona\n\nBot lama.\n"
KB = "## Profil\n\nRS lama.\n"


@pytest.fixture(autouse=True)
def berkas(monkeypatch, tmp_path):
    (tmp_path / "prompts").mkdir()
    (tmp_path / "kb").mkdir()
    sp, kb = tmp_path / "prompts" / "system.md", tmp_path / "kb" / "info_rs.md"
    sp.write_text(SYSTEM, encoding="utf-8")
    kb.write_text(KB, encoding="utf-8")
    monkeypatch.setattr(settings, "SYSTEM_PROMPT_PATH", str(sp))
    monkeypatch.setattr(settings, "KB_PATH", str(kb))
    return sp, kb


async def masuk(client):
    await make_user("sari")
    return await login(client, "sari")


async def simpan(client, csrf, berkas="system", isi="# Persona\n\nBot baru.\n", v=None):
    awal = SYSTEM if berkas == "system" else KB
    return await client.post("/prompt/simpan", headers=htmx_headers(csrf),
                             data={"berkas": berkas, "versi": v or versi(awal), "isi": isi})


async def test_halaman_menampilkan_kedua_berkas(client, berkas):
    await masuk(client)
    resp = await client.get("/prompt")
    assert resp.status_code == 200
    assert "Bot lama." in resp.text and "RS lama." in resp.text and "1 topik" in resp.text
    assert "(di luar web)" in resp.text and "Belum ada cadangan" in resp.text


async def test_simpan_membuat_cadangan_dan_berlaku_untuk_bot(client, berkas):
    sp, _ = berkas
    csrf = await masuk(client)
    assert system_prompt().isi == SYSTEM.strip()
    resp = await simpan(client, csrf, isi="# Persona\r\n\r\nBot baru.\r\n")
    assert resp.status_code == 200 and "system.md disimpan" in resp.text
    assert 'hx-swap-oob="outerHTML"' in resp.text and "oleh sari" in resp.text

    assert sp.read_text(encoding="utf-8") == "# Persona\n\nBot baru.\n"      # CRLF dinormalkan
    assert system_prompt().isi == "# Persona\n\nBot baru."                    # dibaca ulang tanpa restart
    [bak] = list(sp.parent.glob("system.*.bak"))
    assert re.fullmatch(r"system\.\d{8}-\d{6}\.bak", bak.name) and bak.read_text(encoding="utf-8") == SYSTEM
    async with async_session_factory() as db:
        r = await db.scalar(select(RiwayatBerkas))
        log = await db.scalar(select(ActivityLog).where(ActivityLog.aksi != "login"))
    assert (r.berkas, r.aksi, r.cadangan) == ("system", "simpan", bak.name)
    assert log.aksi == "simpan_berkas" and bak.name in log.detail


async def test_tanpa_perubahan_tidak_membuat_cadangan(client, berkas):
    sp, _ = berkas
    csrf = await masuk(client)
    resp = await simpan(client, csrf, isi=SYSTEM)
    assert "Tidak ada perubahan" in resp.text and not list(sp.parent.glob("*.bak"))


async def test_versi_lama_ditolak_agar_tidak_menimpa(client, berkas):
    sp, _ = berkas
    csrf = await masuk(client)
    sp.write_text("diubah orang lain", encoding="utf-8")
    resp = await simpan(client, csrf)
    assert resp.status_code == 409 and "sudah diubah" in resp.text
    assert sp.read_text(encoding="utf-8") == "diubah orang lain"


@pytest.mark.parametrize("berkas_,isi,pesan", [
    ("system", "   ", "tidak boleh kosong"),
    ("info_rs", "Teks tanpa heading", "minimal satu topik"),
    ("info_rs", "## BPJS\n\na\n\n## BPJS\n\nb", "Topik ganda: BPJS"),
])
async def test_validasi_mengembalikan_teks_pengguna(client, berkas, berkas_, isi, pesan):
    csrf = await masuk(client)
    resp = await simpan(client, csrf, berkas=berkas_, isi=isi)
    assert resp.status_code == 422 and pesan in resp.text and "data-belum" in resp.text
    if isi.strip():
        assert isi.split("\n")[0] in resp.text
    assert berkas[1 if berkas_ == "info_rs" else 0].read_text(encoding="utf-8") in (SYSTEM, KB)


async def test_lihat_dan_pulihkan_cadangan(client, berkas):
    _, kb = berkas
    csrf = await masuk(client)
    await simpan(client, csrf, berkas="info_rs", isi="## Profil\n\nRS baru.\n\n## Parkir\n\nLuas.\n")
    assert list(knowledge_base().topik) == ["Profil", "Parkir"]
    async with async_session_factory() as db:
        r = await db.scalar(select(RiwayatBerkas))

    lihat = await client.get(f"/prompt/cadangan/{r.id}", headers=htmx_headers())
    assert "RS lama." in lihat.text
    resp = await client.post(f"/prompt/cadangan/{r.id}/pulihkan", headers=htmx_headers(csrf))
    assert resp.status_code == 200 and "dipulihkan" in resp.text
    assert kb.read_text(encoding="utf-8") == KB
    assert sorted(b.read_text(encoding="utf-8") for b in kb.parent.glob("*.bak")) == [
        "## Profil\n\nRS baru.\n\n## Parkir\n\nLuas.\n", KB]                  # isi sebelum pulihkan dicadangkan
    async with async_session_factory() as db:
        aksi = list(await db.scalars(select(ActivityLog.aksi).where(ActivityLog.aksi != "login").order_by(ActivityLog.id)))
    assert aksi == ["simpan_berkas", "pulihkan_berkas"]


async def test_cadangan_tidak_ada_404(client, berkas):
    csrf = await masuk(client)
    await simpan(client, csrf)
    async with async_session_factory() as db:
        r = await db.scalar(select(RiwayatBerkas))
    for bak in Path(berkas[0]).parent.glob("*.bak"):
        bak.unlink()
    assert (await client.get(f"/prompt/cadangan/{r.id}", headers=htmx_headers())).status_code == 404
    assert (await client.post(f"/prompt/cadangan/{r.id}/pulihkan", headers=htmx_headers(csrf))).status_code == 404
    assert (await client.post("/prompt/simpan", headers=htmx_headers(csrf),
                              data={"berkas": "../etc", "versi": "x", "isi": "a"})).status_code == 404
