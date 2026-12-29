"""Rakit prototype klik-able dari aplikasi asli: template & CSS/JS di app/ dirender dengan DATA CONTOH, lalu disimpan
sebagai HTML statis (GitHub Pages). Jalankan ulang setelah tampilan aplikasi berubah:

    TEST_DATABASE_URL="mysql+asyncmy://...:33081/drdarsobot_test" uv run python wireframe/prototype/build.py

Database *_test DIKOSONGKAN; jangan dijalankan bersamaan dengan pytest. .env tidak dibaca, GOWA & LLM ditiru.
Isi prompts/ dan kb/ yang tampil di menu Prompt & Info RS = isi berkas di repo saat ini.
"""
import asyncio
import hashlib
import html
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy.engine import make_url

HERE = Path(__file__).resolve().parent
AKAR = HERE.parent.parent
STATIC = AKAR / "app/static"
BAGIAN = HERE / "bagian"                 # potongan halaman yang diambil htmx
SANDI = "contoh-prototype"

DB = os.environ.get("TEST_DATABASE_URL", "")
if not DB or not (make_url(DB).database or "").endswith("_test"):
    sys.exit("Set TEST_DATABASE_URL ke database berakhiran _test (isinya dikosongkan).")

# Folder kerja sementara: berkas prompt/KB disalin, .env proyek tidak terbaca, cadangan contoh tidak mengotori repo
KERJA = Path(tempfile.mkdtemp(prefix="drdarsobot-prototype-"))
for f in ("prompts/system.md", "prompts/balasan_cepat.yaml", "kb/info_rs.md"):
    (KERJA / f).parent.mkdir(exist_ok=True)
    shutil.copy(AKAR / f, KERJA / f)
os.chdir(KERJA)
os.environ.update({
    "DATABASE_URL": DB, "SECRET_KEY": "prototype-" + "x" * 32, "DEBUG": "true", "COOKIE_SECURE": "false",
    "GOWA_BASE_URL": "http://gowa.contoh", "GOWA_BASIC_AUTH": "", "LLM_BASE_URL": "http://llm.contoh",
    "LLM_API_KEY": "contoh", "LLM_MODEL": "gemini-2.5-flash", "LLM_TEMPERATURE": "0.2", "SIMRS_MODE": "mock",
    "DEVICE_LABELS": "info:Info Publik,igd:Hotline IGD,poli:CS Poli", "HOTLINE_IGD": "(0357) 000-000 (contoh)",
    "LOKASI_IGD": "", "LOG_RETENSI_HARI": "0", "TAKEOVER_TIMEOUT_MENIT": "30", "DISPLAY_TIMEZONE": "Asia/Jakarta",
})
sys.path.insert(0, str(AKAR))

import httpx  # noqa: E402
from sqlalchemy import delete, insert, text  # noqa: E402

from app.auth import service as auth  # noqa: E402
from app.auth.dependencies import SESSION_COOKIE, csrf_token_for  # noqa: E402
from app.auth.models import LoginFailure, User  # noqa: E402
from app.bot.models import MessageLog  # noqa: E402
from app.bot.service import hash_nomor  # noqa: E402
from app.core.database import Base, async_session_factory, engine  # noqa: E402
from app.core.dependencies import get_http_client  # noqa: E402
from app.core.discovery import import_domain_modules  # noqa: E402
from app.devices.models import DeviceEvent  # noqa: E402
from app.logs.models import ActivityLog  # noqa: E402
from app.main import app  # noqa: E402
from app.prompts.models import RiwayatBerkas  # noqa: E402
from app.webhook.models import Percakapan, Perhatian, Takeover  # noqa: E402

import_domain_modules("models")
KINI = datetime.now(UTC).replace(tzinfo=None, microsecond=0)
acak = random.Random(20261229)


def lalu(**kw) -> datetime:
    return KINI - timedelta(**kw)


# ---------------------------------------------------------------- layanan tiruan

ANAK, KAMAR, INFO = "get_jadwal_dokter", "get_ketersediaan_kamar", "get_info_rs"
IGD = ("Bapak/Ibu, keluhan tersebut bisa jadi kondisi gawat darurat. Mohon segera datang ke IGD RSUD dr. Darsono yang "
       "buka 24 jam nggih, jangan menunggu balasan chat ini.\n\nHotline IGD: (0357) 000-000 (contoh)")
# pertanyaan → (tool, argumen, jawaban). Isi jawaban mengikuti data dummy app/bot/simrs.py & kb/info_rs.md
TANYA = {
    "Dokter anak hari Kamis jam berapa?": (ANAK, {"poli": "Anak", "hari": "Kamis"},
        "Nggih, Bapak/Ibu. Poli Anak hari Kamis dilayani dr. Rina Kusuma, Sp.A pukul 09.00–13.00."),
    "Kalau hari Rabu?": (ANAK, {"poli": "Anak", "hari": "Rabu"},
        "Hari Rabu Poli Anak dilayani dr. Andi Pratama, Sp.A pukul 08.00–12.00 nggih, Bapak/Ibu."),
    "Kamar VIP masih ada?": (KAMAR, {"kelas_kamar": "VIP"},
        "Untuk saat ini kamar VIP di Ruang Wijaya Kusuma tersedia 2 dari 6 nggih, Bapak/Ibu."),
    "Anak saya demam 3 hari, minum obat apa ya?": (None, {},
        "Mohon maaf Bapak/Ibu, kami tidak dapat memberikan saran pengobatan. Sebaiknya putranya diperiksakan ke Poli Anak "
        "nggih. Bila kondisinya memburuk, mohon segera ke IGD yang buka 24 jam."),
    "Jadwal poli penyakit dalam hari Jumat?": (ANAK, {"poli": "Penyakit Dalam", "hari": "Jumat"},
        "Hari Jumat Poli Penyakit Dalam dilayani dr. Budi Santoso, Sp.PD pukul 07.30–10.00 nggih."),
    "Dokter kandungan praktik hari apa saja?": (ANAK, {"poli": "Kandungan"},
        "Poli Kandungan dilayani dr. Sari Wulandari, Sp.OG: Selasa 08.00–12.00 dan Sabtu 08.00–10.30 nggih."),
    "Kamar kelas 3 masih ada yang kosong?": (KAMAR, {"kelas_kamar": "Kelas 3"},
        "Kelas 3 tersedia 7 dari 24 di Ruang Anggrek dan 3 dari 12 di Ruang Anak (Dahlia) nggih, Bapak/Ibu."),
    "Kalau pakai BPJS syaratnya apa?": (INFO, {"topik": "BPJS"},
        "Pasien BPJS mohon membawa kartu JKN/KTP dan surat rujukan dari faskes tingkat pertama nggih, kecuali kondisi "
        "gawat darurat."),
    "Pendaftaran buka jam berapa?": (INFO, {"topik": "Jam Operasional"},
        "Pendaftaran rawat jalan Senin–Kamis 07.00–12.00, Jumat 07.00–10.00, Sabtu 07.00–11.00 nggih. IGD buka 24 jam."),
    "Assalamualaikum": (None, {}, "Waalaikumsalam, Bapak/Ibu. Ada yang bisa kami bantu nggih?"),
    "Matur nuwun": (None, {}, "Sami-sami, Bapak/Ibu. Semoga lekas sehat nggih."),
}
PERANGKAT = [("info", "6281100000001", "logged_in"), ("igd", "6281100000002", "logged_in"),
             ("poli", "6281100000003", "disconnected")]


async def layanan(req: httpx.Request) -> httpx.Response:
    p = req.url.path
    if p.endswith("/chat/completions"):
        pesan = json.loads(req.content)["messages"]
        tool, arg, jawab = TANYA[next(m["content"] for m in reversed(pesan) if m["role"] == "user")]
        if tool and pesan[-1]["role"] != "tool":
            await asyncio.sleep(0.9)
            m = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {
                "name": tool, "arguments": json.dumps(arg, ensure_ascii=False)}}]}
            return httpx.Response(200, json={"choices": [{"message": m}], "usage": {"total_tokens": 1180}})
        await asyncio.sleep(1.2)
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": jawab}}],
                                         "usage": {"total_tokens": 226 if tool else 1090}})
    if p == "/devices":
        return httpx.Response(200, json={"results": [
            {"id": i, "display_name": "", "state": s, "jid": f"{n}@s.whatsapp.net"} for i, n, s in PERANGKAT]})
    if p.endswith("/login/code"):
        return httpx.Response(200, json={"results": {"pair_code": "CNTH1234"}})
    if p.endswith("/login"):
        return httpx.Response(200, json={"results": {"qr_link": "/statics/qrcode/scan-qr-contoh-0001.png",
                                                     "qr_duration": 30}})
    return httpx.Response(404)


# ---------------------------------------------------------------- data contoh

class Isi:
    """Kumpulkan baris percakapan + message_log dengan ID berurutan menurut waktu."""

    def __init__(self):
        self.pesan, self.log, self.n = [], [], 0

    def tambah(self, dev, nomor, waktu, teks, pengirim, user_id=None, balas=None) -> int:
        self.n += 1
        self.pesan.append({"id": self.n, "device_id": dev, "nomor_wa": nomor, "jid": f"{nomor}@s.whatsapp.net",
                           "pesan": teks, "arah": "masuk" if pengirim == "pasien" else "keluar", "pengirim": pengirim,
                           "user_id": user_id, "wa_message_id": f"P{self.n}", "balasan_untuk_id": balas,
                           "created_at": waktu})
        return self.n

    def bot(self, dev, nomor, waktu, tanya, jawab, tool=None, arg=None, status="ok", sumber=None, darurat=False):
        masuk = self.tambah(dev, nomor, waktu, tanya, "pasien")
        ms = 3 if darurat else acak.randint(1100, 3300)
        w = waktu + timedelta(milliseconds=ms)
        keluar = self.tambah(dev, nomor, w, jawab, "bot", balas=masuk)
        langkah = []
        if sumber == "simrs":
            langkah = [{"langkah": "tool", "nama": tool, "error": "SIMRS tidak dapat dihubungi: ReadTimeout"}]
        elif sumber == "llm":
            langkah = [{"langkah": "llm", "error": "LLM menolak permintaan: HTTP 503"}]
        self.log.append({
            "device_id": dev, "nomor_wa_hash": hash_nomor(nomor), "percakapan_id": keluar, "pesan": tanya,
            "jawaban": jawab, "model": "filter_darurat" if darurat else "gemini-2.5-flash",
            "tools": [{"nama": tool, "argumen": arg or {}}] if tool else [], "darurat": darurat,
            "tokens": 0 if darurat else acak.randint(1000, 1600), "latency_ms": ms, "status": status,
            "sumber_error": sumber, "detail_json": {"langkah": langkah}, "created_at": w})
        return len(self.log)

    async def simpan(self, db):
        for model, baris in ((Percakapan, self.pesan), (MessageLog, self.log)):
            for i in range(0, len(baris), 1000):
                await db.execute(insert(model), baris[i:i + 1000])


GAGAL_KAMAR = ("Mohon maaf Bapak/Ibu, data kamar sedang tidak dapat diakses. Silakan menanyakan langsung ke bagian admisi "
               "nggih.")
GAGAL_JADWAL = ("Mohon maaf Bapak/Ibu, data jadwal sedang tidak dapat diakses. Silakan menanyakan ke loket pendaftaran "
                "nggih.")


def riwayat_lama(isi: Isi, uid: dict) -> None:
    """60 hari lalu lintas acak (angka Dashboard & Log); dihapus lagi sebelum Live Chats dirender."""
    awal_hari = (KINI + timedelta(hours=7)).replace(hour=0, minute=0, second=0) - timedelta(hours=7)
    waktu = []
    for h in range(60, -1, -1):
        for _ in range(acak.randint(28, 46) if (awal_hari - timedelta(days=h, hours=-7)).weekday() == 6
                       else acak.randint(70, 115)):
            w = awal_hari - timedelta(days=h) + timedelta(minutes=acak.triangular(5.5 * 60, 21 * 60, 9 * 60))
            if w < lalu(hours=2):
                waktu.append(w)
    for w in sorted(waktu):
        dev = acak.choices(["info", "igd", "poli"], [6, 1, 3])[0]
        nomor = f"62812000{acak.randint(10000, 99999)}"
        x = acak.random()
        if x < 0.02:
            isi.bot(dev, nomor, w, "Bapak saya sesak nafas, harus ke mana?", IGD, darurat=True)
        elif x < 0.035:
            isi.bot(dev, nomor, w, "Kamar kelas 1 masih ada?", GAGAL_KAMAR, KAMAR, {"kelas_kamar": "Kelas 1"},
                    "error", "simrs")
        elif x < 0.04:
            isi.bot(dev, nomor, w, "Jadwal dokter hari ini?", "Mohon maaf Bapak/Ibu, layanan sedang mengalami gangguan.",
                    status="error", sumber="llm")
        elif x < 0.08:
            isi.tambah(dev, nomor, w, "Bisa bicara dengan petugas?", "pasien")
            isi.tambah(dev, nomor, w + timedelta(minutes=2), "Nggih Bapak/Ibu, saya bantu.", "operator",
                       uid[acak.choice(["sari", "budi"])])
        else:
            tanya, (tool, arg, jawab) = acak.choice(list(TANYA.items()))
            if tanya == "Kalau hari Rabu?":
                tanya = "Dokter anak hari Rabu ada?"
            isi.bot(dev, nomor, w, tanya, jawab, tool, arg, "cache" if tool in (ANAK, KAMAR) and x > 0.985 else "ok")


def percakapan_kini(isi: Isi, uid: dict) -> dict:
    """Percakapan Live Chats. Nomor 0812-0000-00xx = nomor contoh."""
    def n(i):
        return f"6281200000{i:03d}"

    kejadian = []                        # (menit lalu, fungsi) → dijalankan urut waktu agar ID berurutan

    def bot(i, dev, menit, tanya, **kw):
        tool, arg, jawab = TANYA[tanya]
        kejadian.append((menit, lambda: isi.bot(dev, n(i), lalu(minutes=menit), tanya, jawab, tool, arg, **kw)))

    def kirim(i, dev, menit, teks, siapa="pasien"):
        kejadian.append((menit, lambda: isi.tambah(dev, n(i), lalu(minutes=menit), teks,
                                                   "pasien" if siapa == "pasien" else "operator", uid.get(siapa))))

    log = {}
    kejadian.append((6, lambda: log.update(darurat=isi.bot(
        "igd", n(11), lalu(minutes=6), "Assalamualaikum, bapak saya sesak nafas dari tadi pagi, harus ke mana nggih?",
        IGD, darurat=True))))
    bot(11, "igd", 4, "Kalau pakai BPJS syaratnya apa?")
    kirim(11, "igd", 2, "Parkirnya di sebelah mana nggih?")
    bot(12, "info", 14, "Assalamualaikum")
    kejadian.append((9, lambda: log.update(gagal=isi.bot(
        "info", n(12), lalu(minutes=9), "Kamar kelas 1 masih ada?", GAGAL_KAMAR, KAMAR, {"kelas_kamar": "Kelas 1"},
        "error", "simrs"))))
    bot(13, "poli", 24, "Dokter kandungan praktik hari apa saja?")
    kirim(13, "poli", 20, "Saya sudah daftar kemarin tapi belum dapat nomor antrean, bisa dibantu?")
    kirim(13, "poli", 7, "Nggih Bapak/Ibu, mohon ke loket pendaftaran membawa KTP, nanti kami cek nomor antreannya.", "sari")
    kirim(13, "poli", 1, "Baik, saya ke loket jam 7 nggih")
    bot(14, "poli", 35, "Pendaftaran buka jam berapa?")
    kirim(14, "poli", 31, "Surat rujukan saya ketinggalan, bagaimana nggih?")
    kirim(14, "poli", 12, "Mohon ditunggu Bapak/Ibu, saya tanyakan ke bagian pendaftaran.", "budi")
    bot(15, "info", 18, "Jadwal poli penyakit dalam hari Jumat?")
    bot(16, "info", 27, "Dokter anak hari Kamis jam berapa?")
    bot(16, "info", 25, "Kalau hari Rabu?")
    bot(16, "info", 24, "Matur nuwun")
    bot(17, "info", 41, "Kamar VIP masih ada?")
    bot(18, "poli", 55, "Anak saya demam 3 hari, minum obat apa ya?")
    bot(19, "info", 72, "Kamar kelas 3 masih ada yang kosong?")
    bot(20, "poli", 95, "Kalau pakai BPJS syaratnya apa?")
    for _, f in sorted(kejadian, key=lambda k: -k[0]):
        f()
    return {"log": log, "takeover": [("poli", n(13), uid["sari"], 19, 7), ("poli", n(14), uid["budi"], 30, 12)],
            "perhatian": [("igd", n(11), "darurat", 'Kata kunci: "sesak nafas"', "darurat", 6),
                          ("info", n(12), "bot_gagal", "SIMRS tidak dapat dihubungi", "gagal", 9)],
            "daftar": [(d, n(i)) for d, i in (("igd", 11), ("info", 12), ("poli", 13), ("poli", 14), ("info", 15),
                                              ("info", 16), ("info", 17), ("poli", 18), ("info", 19), ("poli", 20))]}


def cadangan(uid: dict) -> list[dict]:
    baris = []
    for berkas, path, daftar in (
        ("system", "prompts/system.md", [(21, "sari"), (15, "budi"), (8, "sari"), (2, "sari")]),
        ("info_rs", "kb/info_rs.md", [(12, "budi"), (4, "sari")]),
    ):
        p = KERJA / path
        teks = p.read_text(encoding="utf-8").rstrip("\n").split("\n")
        for i, (hari, siapa) in enumerate(daftar):
            w = lalu(days=hari, minutes=37 * i)
            nama = f"{p.stem}.{w + timedelta(hours=7):%Y%m%d-%H%M%S}.bak"
            potong = len(teks) - (len(daftar) - i)          # versi lama = isi sekarang tanpa baris-baris terakhir
            (p.parent / nama).write_text("\n".join(teks[:potong]) + "\n", encoding="utf-8")
            baris.append({"berkas": berkas, "aksi": "simpan", "cadangan": nama, "user_id": uid[siapa], "created_at": w})
    return baris


async def isi_data() -> dict:
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=AKAR, check=True, capture_output=True)
    async with engine.begin() as c:
        await c.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        for t in Base.metadata.sorted_tables:
            await c.execute(text(f"TRUNCATE TABLE {t.name}"))
        await c.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
    uid = {}
    for username, nama in (("sari", "Sari Handayani"), ("budi", "Budi Prasetyo"), ("dewi", "Dewi Anjani"),
                           ("rina", "Rina Wulan"), ("agus", "Agus Setiawan")):
        async with async_session_factory() as db:
            uid[username] = (await auth.create_user(db, username, SANDI, "admin", nama)).id
    isi = Isi()
    riwayat_lama(isi, uid)
    batas = isi.n
    kini = percakapan_kini(isi, uid)
    async with async_session_factory() as db, db.begin():
        await isi.simpan(db)
        for siapa, w in (("budi", lalu(minutes=48)), ("agus", lalu(days=33)), ("rina", lalu(days=1, hours=3))):
            (await db.get(User, uid[siapa])).login_terakhir = w
        (await db.get(User, uid["agus"])).aktif = False
        db.add_all(LoginFailure(user_id=uid["rina"], ip="192.0.2.10", created_at=lalu(minutes=3)) for _ in range(5))
        for d, n, u, mulai, akhir in kini["takeover"]:
            db.add(Takeover(device_id=d, nomor_wa=n, user_id=u, mulai=lalu(minutes=mulai),
                            aktivitas_terakhir=lalu(minutes=akhir)))
        for d, n, jenis, ket, log, menit in kini["perhatian"]:
            db.add(Perhatian(device_id=d, nomor_wa=n, jenis=jenis, keterangan=ket, message_log_id=kini["log"][log],
                             created_at=lalu(minutes=menit)))
        for d, ev, ket, siapa, w in (
            ("info", "terhubung", "QR dipindai dari web", "sari", lalu(days=24)),
            ("igd", "terhubung", "QR dipindai dari web", "sari", lalu(days=24, minutes=-6)),
            ("poli", "terhubung", "Kode pairing dimasukkan di HP", "budi", lalu(days=20)),
            ("igd", "terputus", "Status GOWA: disconnected", None, lalu(days=5, hours=2)),
            ("igd", "terhubung", "QR dipindai dari web", "budi", lalu(days=5, hours=1)),
            ("poli", "terputus", "Status GOWA: disconnected", None, lalu(minutes=1)),
        ):
            db.add(DeviceEvent(device_id=d, event=ev, keterangan=ket, user_id=uid.get(siapa), created_at=w))
        simpanan = cadangan(uid)
        await db.execute(insert(RiwayatBerkas), simpanan)
        jejak = [(b["created_at"], b["user_id"], "simpan_berkas",
                  f'{b["cadangan"].split(".")[0]}.md · cadangan {b["cadangan"]}') for b in simpanan]
        for h in range(14, 0, -1):
            jejak += [(lalu(days=h, minutes=acak.randint(0, 300)), uid[s], "login", "IP 192.0.2.10") for s in ("sari", "budi")]
        jejak += [
            (lalu(days=24), uid["sari"], "hubungkan_perangkat", "Info Publik · info"),
            (lalu(days=20), uid["budi"], "hubungkan_perangkat", "CS Poli · poli"),
            (lalu(days=6), uid["sari"], "tambah_pengguna", "Dewi Anjani · dewi"),
            (lalu(days=33), uid["sari"], "nonaktifkan_pengguna", "Agus Setiawan · agus"),
            (lalu(days=1), uid["budi"], "tandai_dicek", "0812-****-0431 · Info Publik"),
            (lalu(days=1, minutes=-9), uid["sari"], "kasus_uji", "kasus_uji.yaml · kamar-vip-masih-ada"),
            (lalu(minutes=48), uid["budi"], "login", "IP 192.0.2.10"),
            (lalu(minutes=30), uid["budi"], "takeover", "0812-****-0014 · CS Poli"),
            (lalu(minutes=19), uid["sari"], "takeover", "0812-****-0013 · CS Poli"),
        ]
        await db.execute(insert(ActivityLog), [
            {"created_at": w, "user_id": u, "aksi": a, "detail": d} for w, u, a, d in sorted(jejak, key=lambda j: j[0])])
    return {**kini, "batas": batas, "uid": uid}


# ---------------------------------------------------------------- HTML aplikasi → HTML statis

HALAMAN = {"/": "dashboard.html", "/dashboard": "dashboard.html", "/live-chats": "live-chats.html",
           "/prompt": "prompt.html", "/coba-bot": "coba-bot.html", "/perangkat": "perangkat.html", "/log": "log.html",
           "/log?tab=aktivitas": "log-aktivitas.html", "/pengguna": "pengguna.html",
           "/akun/password": "ganti-password.html", "/login": "index.html",
           **{f"/perangkat?d={i}": f"perangkat-{i}.html" for i, _, _ in PERANGKAT}}
RE_TAG = re.compile(r"<[a-z][a-z0-9]*\b[^>]*>", re.S)


def _buang(tag: str, *nama: str) -> str:
    for a in nama:
        tag = re.sub(rf"""\s{a}(?:=(?:"[^"]*"|'[^']*'))?(?=[\s>])""", "", tag)
    return tag


def statis(isi: str, peta: dict[str, str]) -> str:
    """Alihkan URL server ke berkas statis. Aksi yang tidak punya padanan statis ditandai data-demo (prototype.js)."""
    def ubah(m: re.Match) -> str:
        t = m[0]
        if 'name="csrf_token"' in t:
            return ""
        t = _buang(t, "hx-headers", "hx-push-url")
        if t.startswith("<body"):
            return t
        if a := re.search(r'\shx-(get|post)="([^"]*)"', t):
            verb, url = a[1], html.unescape(a[2])
            tujuan = peta.get(f"{verb.upper()} {url}")
            polling = re.search(r'\shx-trigger="[^"]*every ', t)
            if tujuan and not polling:
                t = t.replace(a[0], f' hx-get="{tujuan}"')
            else:
                diam = " hx-trigger=" in t                  # polling/filter: dilepas; filter ditangani prototype.js
                t = _buang(t, "hx-get", "hx-post", "hx-trigger", "hx-target", "hx-select", "hx-swap", "hx-include",
                           "hx-confirm", "hx-vals", "hx-indicator", "hx-disabled-elt")
                if not diam:
                    t = re.sub(r"^<(\w+)", r"<\1 data-demo", t)
        if a := re.search(r'\shref="(/[^"]*)"', t):
            url = html.unescape(a[1])
            if url.startswith("/static/"):
                t = t.replace(a[1], a[1].removeprefix("/static/css/"))
            elif "hal=" in url:
                t = re.sub(r"^<a", "<a data-demo", t.replace(a[1], "#"))
            else:
                t = t.replace(a[1], HALAMAN.get(url) or HALAMAN[url.split("?")[0]])
        t = re.sub(r'\ssrc="/static/', ' src="', t)
        t = re.sub(r'\ssrc="/perangkat/qr/[^"]*"', ' src="qr-contoh.svg"', t)
        t = re.sub(r' method="post" action="/logout"', ' action="index.html"', t)
        t = re.sub(r' method="post" action="/login"', ' action="dashboard.html"', t)
        return re.sub(r' method="post" action="/akun/password"', " data-demo", t)

    isi = RE_TAG.sub(ubah, isi)
    isi = re.sub(r'\s*<script defer src="js/vendor/alpine[^"]*"></script>', "", isi)
    v = hashlib.sha256(b"".join((HERE / f).read_bytes() for f in ("prototype.css", "prototype.js"))).hexdigest()[:12]
    isi = isi.replace("</head>", f'  <link rel="stylesheet" href="prototype.css?v={v}">\n'
                                 f'  <script defer src="prototype.js?v={v}"></script>\n</head>')
    if sisa := re.findall(r'(?:href|src|action|hx-\w+)="/[^"]*"', isi):
        raise RuntimeError(f"URL server belum dialihkan: {sisa[:5]}")
    return "\n".join(b.rstrip() for b in isi.splitlines()) + "\n"


def qr_contoh() -> str:
    """Gambar mirip QR untuk ilustrasi; sengaja bukan QR yang bisa dipindai."""
    n, r = 29, random.Random(7)
    titik = {(x, y) for x in range(n) for y in range(n) if r.random() < 0.5}
    for ox, oy in ((0, 0), (n - 7, 0), (0, n - 7)):
        for x in range(-1, 8):
            for y in range(-1, 8):
                tepi = x in (0, 6) and 0 <= y <= 6 or y in (0, 6) and 0 <= x <= 6
                titik.discard((ox + x, oy + y))
                if tepi or (2 <= x <= 4 and 2 <= y <= 4):
                    titik.add((ox + x, oy + y))
    d = "".join(f"M{x + 2} {y + 2}h1v1h-1z" for x, y in sorted(titik))
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n + 4} {n + 4}" shape-rendering="crispEdges">'
            f'<rect width="100%" height="100%" fill="#fff"/><path d="{d}"/></svg>\n')


def salin_aset() -> None:
    css = (STATIC / "css/app.css").read_text(encoding="utf-8")
    (HERE / "app.css").write_text("/* SALINAN app/static/css/app.css, dibuat oleh build.py: jangan disunting di sini. */\n"
                                  + css.replace("../fonts/", "fonts/"), encoding="utf-8")
    shutil.copytree(STATIC / "fonts", HERE / "fonts", dirs_exist_ok=True)
    (HERE / "js/vendor").mkdir(parents=True, exist_ok=True)
    for f in ("app.js", "chats.js", "coba-bot.js", "perangkat.js", "prompt.js", "vendor/htmx.min.js"):
        shutil.copy(STATIC / "js" / f, HERE / "js" / f)
    (HERE / "qr-contoh.svg").write_text(qr_contoh(), encoding="utf-8")


async def rakit() -> None:
    data = await isi_data()
    app.dependency_overrides[get_http_client] = lambda: tiruan
    tulis: dict[str, str] = {}
    async with httpx.AsyncClient(transport=httpx.MockTransport(layanan)) as tiruan, \
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://prototype") as c:

        async def ambil(url: str, berkas: str, peta: dict | None = None, kirim: dict | None = None, **params) -> str:
            r = await (c.get(url, params=params or None) if kirim is None else c.post(url, data=kirim, headers=csrf))
            if r.status_code != 200:
                raise RuntimeError(f"{url}: HTTP {r.status_code}")
            tulis[berkas] = statis(r.text, peta or {})
            return r.text

        csrf: dict = {}
        masuk = await ambil("/login", "index.html")
        tulis["index.html"] = (
            tulis["index.html"].replace('name="username"', 'value="sari"').replace('name="password"', 'value="contoh123"')
            .replace('<p class="px-note">', '<p class="px-note">Prototype dengan data contoh: klik Masuk untuk membuka Dashboard. '))
        token = re.search(r'name="csrf_token" value="([^"]+)"', masuk)[1]
        r = await c.post("/login", data={"username": "sari", "password": SANDI, "csrf_token": token})
        assert r.status_code == 303, r.status_code
        csrf["X-CSRF-Token"] = csrf_token_for(auth.hash_token(c.cookies[SESSION_COOKIE]))
        async with async_session_factory() as db, db.begin():        # IP lokal login → IP dokumentasi
            await db.execute(text("UPDATE activity_log SET detail = REPLACE(detail, '127.0.0.1', '192.0.2.10')"))

        # Coba Bot: alur bot sungguhan dengan LLM tiruan
        sesi = "c0ba0b07c0ba0b07"
        for t in [*list(TANYA)[:4], "Bapak saya sesak nafas, harus ke mana?"]:
            r = await c.post("/coba-bot/kirim", data={"sesi": sesi, "pesan": t}, headers=csrf)
            assert r.status_code == 200, r.text
        peta = {}
        for i, u in enumerate(sorted(set(re.findall(r'hx-get="(/coba-bot/proses/\d+)"',
                                                    (await c.get("/coba-bot", params={"sesi": sesi})).text))), 1):
            peta[f"GET {u}"] = f"bagian/proses-{i}.html"
            await ambil(u, f"bagian/proses-{i}.html")
        await ambil("/coba-bot", "coba-bot.html", peta, sesi=sesi)

        for rentang in ("hari", "7", "30"):
            for dev in ("", *(i for i, _, _ in PERANGKAT)):
                h = await ambil("/dashboard", "dashboard.html", rentang=rentang, perangkat=dev)
                dash = statis(h[h.index("<main class=\"db-main"):h.index("</main>", h.index("id=\"dash\"")) + 7], {})
                tulis[f"bagian/dashboard-{rentang}-{dev or 'semua'}.html"] = dash
        await ambil("/dashboard", "dashboard.html")
        await ambil("/log", "log.html")
        await ambil("/log", "log-aktivitas.html", tab="aktivitas")
        await ambil("/akun/password", "ganti-password.html")

        h = (await c.get("/pengguna")).text
        peta = {"GET /pengguna/tambah": "bagian/pengguna-tambah.html"}
        await ambil("/pengguna/tambah", "bagian/pengguna-tambah.html")
        for u, i in re.findall(r'hx-get="(/pengguna/(\d+)/reset)"', h):
            peta[f"GET {u}"] = f"bagian/pengguna-reset-{i}.html"
            await ambil(u, f"bagian/pengguna-reset-{i}.html")
        await ambil("/pengguna", "pengguna.html", peta)

        h = (await c.get("/prompt")).text
        peta = {}
        for i, u in enumerate(sorted(set(re.findall(r'hx-get="(/prompt/cadangan/\d+)"', h))), 1):
            peta[f"GET {u}"] = f"bagian/cadangan-{i}.html"
            await ambil(u, f"bagian/cadangan-{i}.html")
        await ambil("/prompt", "prompt.html", peta)

        peta = {"POST /perangkat/hubungkan": "bagian/perangkat-qr.html",
                "POST /perangkat/hubungkan-kode": "bagian/perangkat-kode.html"}
        await ambil("/perangkat/hubungkan", "bagian/perangkat-qr.html", kirim={"d": "poli"})
        await ambil("/perangkat/hubungkan-kode", "bagian/perangkat-kode.html", kirim={"d": "poli", "nomor": "081100000003"})
        for i, _, _ in PERANGKAT:
            await ambil("/perangkat", f"perangkat-{i}.html", peta, d=i)
        await ambil("/perangkat", "perangkat.html", peta)

        # Live Chats: hanya percakapan contoh; tiap percakapan dirender per keadaan lewat aksi sungguhan
        async with async_session_factory() as db, db.begin():
            await db.execute(delete(Percakapan).where(Percakapan.id <= data["batas"]))
        def url_chat(d, n):
            return f"/live-chats/chat?d={d}&n={n}"
        buka = {f"GET {url_chat(d, n)}": f"bagian/chat-{n[-2:]}.html" for d, n in data["daftar"]}

        def aksi(n):
            return {f"POST /live-chats/{a}": f"bagian/chat-{n[-2:]}-{k}.html"
                    for a, k in (("tandai-dicek", "dicek"), ("ambil-alih", "operator"), ("kembalikan", "bot"))}
        d, n = data["daftar"][0]
        await ambil("/live-chats", "live-chats.html", buka | aksi(n), d=d, n=n)
        diambil = {t[1] for t in data["takeover"]}
        for d, n in data["daftar"]:
            h = await ambil("/live-chats/chat", f"bagian/chat-{n[-2:]}.html", aksi(n), d=d, n=n)
            urut = ["kembalikan", "ambil-alih"] if n in diambil else ["ambil-alih", "kembalikan"]
            for a in (["tandai-dicek"] if "tandai-dicek" in h else []) + urut:
                await ambil(f"/live-chats/{a}", aksi(n)[f"POST /live-chats/{a}"], aksi(n), kirim={"d": d, "n": n})

    # Ditulis setelah semua berhasil: render yang gagal tidak meninggalkan prototype setengah jadi
    salin_aset()
    BAGIAN.mkdir(exist_ok=True)
    for f, isi in tulis.items():
        (HERE / f).write_text(isi, encoding="utf-8")
    await engine.dispose()
    print(f"{len(tulis)} berkas ditulis ke {HERE}")


if __name__ == "__main__":
    try:
        asyncio.run(rakit())
    finally:
        os.chdir(AKAR)
        shutil.rmtree(KERJA, ignore_errors=True)
