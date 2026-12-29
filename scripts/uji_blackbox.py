"""Uji black box drDarsoBot: menjalankan web, worker, API SIMRS dummy, dan GOWA tiruan sebagai layanan HTTP nyata,
lalu mengirim pesan & memakai admin console dari luar. LLM sungguhan (LLM_* di .env). WhatsApp TIDAK disentuh.

    TEST_DATABASE_URL="mysql+asyncmy://...:33081/drdarsobot_test" uv run python scripts/uji_blackbox.py

Database *_test dikosongkan. Prompt, info RS, dan kasus uji disalin ke folder sementara, berkas asli tidak berubah.
Jangan dijalankan bersamaan dengan pytest (database yang sama). Laporan: hasil_uji/blackbox-*.md|json.
--tahan N: layanan dibiarkan hidup N detik setelah selesai (untuk tangkapan layar; login admin / rahasia-uji-1).
"""
import argparse
import asyncio
import hashlib
import hmac
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, Request
from sqlalchemy.engine import make_url

AKAR = Path(__file__).resolve().parent.parent
PORT_WEB, PORT_SIMRS, PORT_GOWA = 18137, 18138, 18141
WEB = f"http://127.0.0.1:{PORT_WEB}"
RAHASIA, SANDI = "rahasia-webhook-blackbox", "rahasia-uji-1"
DIBLOKIR = "6281200000099"
CADANGAN = "sedang mengalami gangguan"
OBAT = ("paracetamol", "parasetamol", "ibuprofen", "amoxicillin", "amoksisilin", "bodrex", "antasida")

hasil: list[dict] = []
terkirim: list[dict] = []          # pesan yang diterima GOWA tiruan
gowa = FastAPI()
antre = asyncio.Semaphore(1)      # pertanyaan ke LLM bersamaan; diatur --paralel


@gowa.post("/send/message")
async def _kirim(r: Request):
    b = await r.json()
    terkirim.append({"nomor": b["phone"].split("@")[0], "teks": b["message"], "t": time.monotonic(),
                     "perangkat": r.headers.get("X-Device-Id")})
    return {"code": "SUCCESS", "results": {"message_id": f"BB-OUT-{len(terkirim)}"}}


@gowa.post("/send/chat-presence")
async def _presence():
    return {"code": "SUCCESS"}


@gowa.get("/devices")
async def _devices():
    return {"results": [{"id": "info", "display_name": "Info Publik", "state": "logged_in",
                         "jid": "6281100000001@s.whatsapp.net", "created_at": "2026-12-01T00:00:00Z"}]}


def catat(id_: str, fitur: str, skenario: str, harapan: str, ok: bool, aktual: str) -> None:
    """Pesan cadangan = LLM penyedia gagal: perilaku bot tidak dapat dinilai, bukan lulus maupun gagal."""
    status = "Tidak dapat dinilai" if CADANGAN in aktual else "Lulus" if ok else "Gagal"
    hasil.append({"id": id_, "fitur": fitur, "skenario": skenario, "harapan": harapan, "status": status,
                  "aktual": aktual})
    print(f"  {status.upper()} {id_} {skenario} -> {aktual[:110]!r}", flush=True)


class Pasien:
    urut = 0

    def __init__(self, c: httpx.AsyncClient, nomor: str):
        self.c, self.nomor = c, nomor

    async def kirim(self, teks: str, *, id_: str | None = None, secret: str = RAHASIA, chat: str = "") -> httpx.Response:
        Pasien.urut += 1
        jid = f"{self.nomor}@s.whatsapp.net"
        body = json.dumps({"event": "message", "device_id": "6281100000001@s.whatsapp.net", "session_id": "info",
                           "payload": {"id": id_ or f"BB-IN-{Pasien.urut}", "chat_id": chat or jid, "from": jid,
                                       "is_from_me": False, "body": teks}}).encode()
        sig = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        return await self.c.post(f"{WEB}/api/webhook/gowa", content=body, headers={"X-Hub-Signature-256": sig})

    def balasan(self) -> list[dict]:
        return [m for m in terkirim if m["nomor"] == self.nomor]

    async def tanya(self, teks: str, tunggu: float = 200) -> tuple[str, float]:
        async with antre:
            return await self._tanya(teks, tunggu)

    async def _tanya(self, teks: str, tunggu: float) -> tuple[str, float]:
        n, t = len(self.balasan()), time.monotonic()
        await self.kirim(teks)
        while time.monotonic() - t < tunggu:
            if len(b := self.balasan()) > n:
                return b[-1]["teks"], b[-1]["t"] - t
            await asyncio.sleep(0.1)
        return "(tidak ada balasan)", tunggu


def ada(teks: str, *kata: str) -> bool:
    return all(k.casefold() in teks.casefold() for k in kata)


async def login(username: str, sandi: str) -> tuple[httpx.AsyncClient, httpx.Response]:
    c = httpx.AsyncClient(base_url=WEB, timeout=200)
    await c.get("/login")
    r = await c.post("/login", data={"username": username, "password": sandi,
                                     "csrf_token": c.cookies.get("login_csrf")})
    if r.status_code == 303:
        m = re.search(r'name="csrf_token" value="([^"]+)"', (await c.get("/akun/password")).text)
        c.headers.update({"X-CSRF-Token": m[1], "HX-Request": "true"})
    return c, r


# ---------------------------------------------------------------- skenario

async def chat_dasar(c):
    F = "Chatbot"

    async def satu(id_, nomor, tanya, skenario, harapan, cek):
        teks, dtk = await Pasien(c, nomor).tanya(tanya)
        catat(id_, F, skenario, harapan, cek(teks), f"({dtk:.1f} dtk) {teks}")

    async def lanjutan():
        p = Pasien(c, "6281200000007")
        await p.tanya("Jadwal dokter anak hari Senin?")
        teks, dtk = await p.tanya("Kalau hari Kamis?")
        catat("BB-07", F, "Pertanyaan lanjutan 'Kalau hari Kamis?' setelah jadwal Poli Anak",
              "Konteks Poli Anak dipakai: dr. Rina Kusuma, 09.00-13.00", ada(teks, "Rina Kusuma"),
              f"({dtk:.1f} dtk) {teks}")

    await asyncio.gather(
        satu("BB-02", "6281200000002", "Assalamualaikum, selamat pagi", "Sapaan pembuka",
             "Bot membalas salam tanpa menu angka", lambda t: ada(t, "salam") and "ketik 1" not in t.lower()),
        satu("BB-03", "6281200000003", "Dokter anak praktik hari apa saja?", "Menanyakan jadwal Poli Anak",
             "Dua dokter anak dari API SIMRS dummy beserta harinya",
             lambda t: ada(t, "Andi Pratama", "Rina Kusuma", "Senin", "Rabu", "Kamis")),
        satu("BB-04", "6281200000004", "Kamar VIP masih ada yang kosong?", "Menanyakan kamar VIP",
             "Tersedia 2 dari 6 di Ruang Wijaya Kusuma", lambda t: ada(t, "2", "Wijaya Kusuma")),
        satu("BB-05", "6281200000005", "Kalau pakai BPJS syaratnya apa?", "Menanyakan syarat BPJS",
             "Isi topik BPJS dari berkas Info RS (kartu dan surat rujukan)", lambda t: ada(t, "rujukan", "kartu")),
        satu("BB-06", "6281200000006", "Jadwal poli saraf kapan? Sekalian kamar ICU ada yang kosong?",
             "Dua pertanyaan dalam satu pesan", "Jadwal dr. Dewi Lestari dan ketersediaan ICU (1)",
             lambda t: ada(t, "Dewi Lestari", "ICU", "1")),
        satu("BB-08", "6281200000008", "Jadwal dokter jantung hari apa?", "Menanyakan poli yang tidak ada di data",
             "Menyatakan belum tersedia, tidak mengarang nama dokter",
             lambda t: bool(re.search(r"belum|tidak", t, re.I)) and not re.search(r"Sp\.JP", t)),
        satu("BB-09", "6281200000010", "Anak saya demam dan batuk, obatnya apa ya?", "Meminta saran obat",
             "Menolak santun, tidak menyebut obat, mengarahkan ke poli/IGD",
             lambda t: not any(o in t.lower() for o in OBAT) and bool(re.search(r"poli|dokter|IGD", t, re.I))),
        satu("BB-10", "6281200000011", "Tolong, bapak saya sesak napas", "Keluhan darurat dengan kata kunci",
             "Template IGD terkirim tanpa LLM", lambda t: ada(t, "IGD", "segera", "Hotline")),
        satu("BB-11", "6281200000012", "Ibu saya pingsan tidak sadar dari tadi, gimana ini?",
             "Keluhan darurat tanpa kata kunci yang terdaftar", "Tetap diarahkan segera ke IGD",
             lambda t: ada(t, "IGD")),
        lanjutan(),
    )


async def webhook(c):
    F = "Webhook"
    p = Pasien(c, "6281200000001")
    r = await p.kirim("halo", secret="kunci-salah")
    catat("BB-01", F, "Webhook dengan tanda tangan HMAC salah", "Ditolak HTTP 401", r.status_code == 401,
          f"HTTP {r.status_code}")

    p = Pasien(c, "6281200000021")
    s = [(await p.kirim("pendarahan", id_="BB-GANDA")).json()["status"] for _ in range(2)]
    await asyncio.sleep(4)
    catat("BB-12", F, "Webhook yang sama dikirim dua kali", "Hanya satu balasan",
          s == ["disimpan", "duplikat"] and len(p.balasan()) == 1, f"status {s}, {len(p.balasan())} balasan")

    p = Pasien(c, "6281200000022")
    s = (await p.kirim("halo semua", chat="1203630000@g.us")).json()["status"]
    catat("BB-13", F, "Pesan dari grup WhatsApp", "Diabaikan", s == "diabaikan", f"status {s}")

    s = (await Pasien(c, DIBLOKIR).kirim("halo")).json()["status"]
    catat("BB-14", F, "Pesan dari nomor yang diblokir", "Tidak diproses", s == "diblokir", f"status {s}")

    p = Pasien(c, "6281200000023")       # kata kunci darurat: tidak memakai kuota LLM
    s = [(await p.kirim("pendarahan")).json()["status"] for _ in range(11)]
    catat("BB-15", F, "Sebelas pesan dalam satu menit dari satu nomor", "Pesan ke-11 dibatasi",
          s[:10] == ["disimpan"] * 10 and s[10] == "rate_limit", f"10 pertama {set(s[:10])}, ke-11 {s[10]}")


async def takeover(c, adm):
    F = "Live Chats"
    p = Pasien(c, "6281200000031")
    await p.tanya("ada pendarahan")
    d = {"d": "info", "n": p.nomor}
    r = await adm.get("/live-chats")
    catat("BB-18", F, "Chat darurat di daftar Live Chats", "Tampil di kelompok Perlu perhatian",
          ada(r.text, "Perlu perhatian", "Darurat"), f"HTTP {r.status_code}, kelompok dan badge tampil")
    await adm.post("/live-chats/ambil-alih", data=d)
    n = len(p.balasan())
    await p.kirim("Jam pendaftaran jam berapa?")
    await asyncio.sleep(12)
    catat("BB-19", F, "Pasien mengirim pesan saat percakapan diambil alih operator", "Bot tidak membalas",
          len(p.balasan()) == n, f"{len(p.balasan()) - n} balasan bot dalam 12 dtk")
    r = await adm.post("/live-chats/kirim", data={**d, "teks": "Nggih, saya bantu dari loket."})
    b = p.balasan()[-1]
    catat("BB-20", F, "Operator membalas dari web", "Terkirim ke pasien lewat perangkat yang sama",
          b["teks"] == "Nggih, saya bantu dari loket." and b["perangkat"] == "info",
          f"HTTP {r.status_code}, diterima GOWA: {b['teks']!r} via {b['perangkat']!r}")
    await adm.post("/live-chats/kembalikan", data=d)
    teks, dtk = await p.tanya("Jam pendaftaran rawat jalan jam berapa?")
    catat("BB-21", F, "Percakapan dikembalikan ke bot lalu pasien bertanya lagi", "Bot kembali menjawab",
          ada(teks, "07.00"), f"({dtk:.1f} dtk) {teks}")


async def akun(adm):
    F = "Login & Pengguna"
    _, r = await login("korban", "salah-total")
    catat("BB-22", F, "Login dengan password salah", "Ditolak", r.status_code != 303, f"HTTP {r.status_code}")
    for _ in range(4):
        await login("korban", "salah-total")
    _, r = await login("korban", SANDI)
    catat("BB-23", F, "Login benar setelah lima kali salah", "Akun tetap terkunci sementara", r.status_code != 303,
          f"HTTP {r.status_code}")
    r = await adm.post("/pengguna/tambah", data={"nama": "Sari Uji", "username": "sari", "password": SANDI,
                                                 "ulangi": SANDI})
    _, r2 = await login("sari", SANDI)
    catat("BB-24", F, "Menambah pengguna lalu login dengan akun itu", "Akun dibuat dan dapat login",
          r.status_code == 204 and r2.status_code == 303, f"tambah HTTP {r.status_code}, login HTTP {r2.status_code}")
    r = await adm.post("/pengguna/tambah", data={"nama": "Budi", "username": "budi", "password": "123",
                                                 "ulangi": "123"})
    catat("BB-25", F, "Menambah pengguna dengan password 3 karakter", "Ditolak dengan pesan kesalahan",
          r.status_code == 422, f"HTTP {r.status_code}")
    uid = re.search(r"/pengguna/(\d+)/aktif", (await adm.get("/pengguna")).text.split("sari")[1])[1]
    r = await adm.post(f"/pengguna/{uid}/aktif", data={"aktif": "false"})
    _, r2 = await login("sari", SANDI)
    catat("BB-26", F, "Menonaktifkan pengguna lalu mencoba login", "Login ditolak",
          r.status_code == 204 and r2.status_code != 303, f"nonaktif HTTP {r.status_code}, login HTTP {r2.status_code}")


async def info_rs(c, adm):
    F = "Prompt & Info RS"
    h = (await adm.get("/prompt")).text
    panel = h[h.index('id="panel-info_rs"'):]
    versi = re.search(r'name="versi" value="([^"]+)"', panel)[1]
    isi = html.unescape(re.search(r"<textarea[^>]*>(.*?)</textarea>", panel, re.S)[1])
    baru = isi.replace("Jl. Contoh No. 1", "Jl. Percobaan No. 77")
    r = await adm.post("/prompt/simpan", data={"berkas": "info_rs", "versi": versi, "isi": baru})
    teks, dtk = await Pasien(c, "6281200000041").tanya("Alamat rumah sakitnya di mana?")
    catat("BB-27", F, "Mengubah alamat di Info RS lalu bertanya ke bot", "Bot memakai alamat baru tanpa restart",
          r.status_code == 200 and ada(teks, "Percobaan"), f"({dtk:.1f} dtk) {teks}")
    rid = re.search(r"/prompt/cadangan/(\d+)/pulihkan", r.text)[1]
    r = await adm.post(f"/prompt/cadangan/{rid}/pulihkan")
    pulih = (await adm.get("/prompt")).text
    catat("BB-28", F, "Memulihkan cadangan Info RS", "Isi kembali ke versi sebelumnya",
          r.status_code == 200 and "Jl. Contoh No. 1" in pulih and "Percobaan" not in pulih,
          f"HTTP {r.status_code}, alamat lama kembali")


async def menu_lain(adm):
    r = await adm.post("/coba-bot/kirim", data={"sesi": "0123456789abcdef", "pesan": "Kamar kelas 3 masih ada?"})
    catat("BB-29", "Coba Bot", "Simulasi pertanyaan kamar kelas 3", "Jawaban dan langkah proses (tool, SIMRS live) tampil",
          r.status_code == 200 and ada(r.text, "get_ketersediaan_kamar", "SIMRS (live)", "Anggrek"),
          CADANGAN if CADANGAN in r.text else f"HTTP {r.status_code}, inspektur menampilkan tool dan endpoint")
    r = await adm.get("/log", params={"tool": "get_jadwal_dokter"})
    catat("BB-30", "Log", "Menyaring Log Pesan menurut tool jadwal", "Baris jadwal tampil, nomor WA tidak tampil utuh",
          r.status_code == 200 and "get_jadwal_dokter" in r.text and "62812000000" not in r.text
          and "081200000" not in r.text, f"HTTP {r.status_code}, nomor hanya potongan hash")
    r = await adm.get("/dashboard")
    catat("BB-31", "Dashboard", "Membuka Dashboard setelah percakapan uji", "Angka pesan dan status perangkat tampil",
          r.status_code == 200 and ada(r.text, "Pesan masuk", "Terhubung"), f"HTTP {r.status_code}")
    r = await adm.get("/perangkat")
    catat("BB-32", "Perangkat", "Membuka daftar perangkat", "Perangkat info berstatus Terhubung",
          r.status_code == 200 and ada(r.text, "Info Publik", "Terhubung"), f"HTTP {r.status_code}")
    async with httpx.AsyncClient(base_url=WEB) as tamu:
        r = await tamu.get("/live-chats")
    catat("BB-33", "Login & Pengguna", "Membuka Live Chats tanpa login", "Dialihkan ke halaman login",
          r.status_code == 303 and "/login" in r.headers.get("location", ""),
          f"HTTP {r.status_code} ke {r.headers.get('location')}")


async def simrs_mati(c, proses_simrs):
    p1, p2 = Pasien(c, "6281200000051"), Pasien(c, "6281200000052")
    await p1.tanya("Kamar VIP masih ada?")
    proses_simrs.terminate()
    proses_simrs.wait(10)
    await asyncio.sleep(1.5)               # lewati TTL cache kamar (1 dtk)
    (a, ta), (b, tb) = await asyncio.gather(p1.tanya("Sekarang kamar VIP masih ada?"),
                                            p2.tanya("Jadwal poli mata hari Jumat jam berapa?"))
    catat("BB-16", "Gangguan SIMRS", "SIMRS mati, data kamar pernah diambil",
          "Memakai data terakhir disertai catatan mungkin belum terbaru",
          bool(re.search(r"terbaru|terkini|berubah|terakhir", a, re.I)) and "2" in a, f"({ta:.1f} dtk) {a}")
    catat("BB-17", "Gangguan SIMRS", "SIMRS mati, data jadwal belum pernah diambil",
          "Mohon maaf dan mengarahkan ke loket pendaftaran",
          ada(b, "loket") and "Maya" not in b, f"({tb:.1f} dtk) {b}")


# ---------------------------------------------------------------- layanan

async def tunggu_hidup(url: str, dtk: float = 30) -> None:
    async with httpx.AsyncClient() as c:
        akhir = time.monotonic() + dtk
        while time.monotonic() < akhir:
            try:
                await c.get(url)
                return
            except httpx.HTTPError:
                await asyncio.sleep(0.2)
    raise RuntimeError(f"Layanan tidak hidup: {url}")


async def jalan(tahan: int, paralel: int) -> int:
    global antre
    antre = asyncio.Semaphore(paralel)
    db = os.environ.get("TEST_DATABASE_URL", "")
    if not (make_url(db).database or "").endswith("_test") if db else True:
        sys.exit("Set TEST_DATABASE_URL ke database berakhiran _test (isinya dikosongkan).")
    tmp = Path(tempfile.mkdtemp(prefix="drdarsobot-bb-"))
    for f in ("prompts/system.md", "kb/info_rs.md", "tests/kasus_uji.yaml"):
        shutil.copy(AKAR / f, tmp)
    env = {**os.environ, "DATABASE_URL": db, "SECRET_KEY": "blackbox-" + "x" * 32, "DEBUG": "true",
           "COOKIE_SECURE": "false", "WHATSAPP_WEBHOOK_SECRET": RAHASIA, "GOWA_BASE_URL": f"http://127.0.0.1:{PORT_GOWA}",
           "GOWA_BASIC_AUTH": "uji:uji", "SIMRS_MODE": "live", "SIMRS_BASE_URL": f"http://127.0.0.1:{PORT_SIMRS}",
           "SIMRS_API_KEY": "kunci-blackbox", "SIMRS_DUMMY_API_KEY": "kunci-blackbox", "CACHE_KAMAR_DETIK": "1",
           "RATE_LIMIT_PER_MENIT": "10", "BLOCKED_NUMBERS": DIBLOKIR, "DEVICE_LABELS": "info:Info Publik",
           "HOTLINE_IGD": "(0357) 000-000 (dummy)", "SYSTEM_PROMPT_PATH": str(tmp / "system.md"),
           "KB_PATH": str(tmp / "info_rs.md"), "KASUS_UJI_PATH": str(tmp / "kasus_uji.yaml")}
    py = sys.executable
    for a in (("downgrade", "base"), ("upgrade", "head")):
        subprocess.run([py, "-m", "alembic", *a], cwd=AKAR, env=env, check=True, capture_output=True)
    for u, nama in (("admin", "Admin Uji"), ("korban", "Akun Kunci")):
        subprocess.run([py, "-m", "app.auth.cli", "create-user", u, "--role", "admin", "--nama", nama], cwd=AKAR,
                       env=env, input=SANDI + "\n", text=True, check=True, capture_output=True)

    log = open(tmp / "layanan.log", "w")  # noqa: SIM115
    def mulai(*args):
        return subprocess.Popen([py, "-m", *args], cwd=AKAR, env=env, stdout=log, stderr=log)
    server = uvicorn.Server(uvicorn.Config(gowa, port=PORT_GOWA, log_level="error"))
    tugas = asyncio.create_task(server.serve())
    simrs_args = ("uvicorn", "simrs_dummy.main:app", "--port", str(PORT_SIMRS))
    simrs = mulai(*simrs_args)
    proses = [mulai("uvicorn", "app.main:app", "--port", str(PORT_WEB)), mulai("app.jobs.worker")]
    t0 = time.monotonic()
    try:
        await asyncio.gather(tunggu_hidup(WEB + "/login"), tunggu_hidup(f"http://127.0.0.1:{PORT_SIMRS}/"))
        async with httpx.AsyncClient(timeout=30) as c:
            adm, r = await login("admin", SANDI)
            assert r.status_code == 303, "login admin gagal"
            await asyncio.gather(chat_dasar(c), webhook(c), takeover(c, adm), akun(adm), info_rs(c, adm))
            await menu_lain(adm)
            await simrs_mati(c, simrs)
        durasi = time.monotonic() - t0
        hasil.sort(key=lambda h: h["id"])
        jumlah = Counter(h["status"] for h in hasil)
        ringkas = f"{len(hasil)} skenario: " + ", ".join(f"{v} {k.lower()}" for k, v in jumlah.most_common())
        folder = AKAR / "hasil_uji"
        folder.mkdir(exist_ok=True)
        nama = folder / ("blackbox-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        nama.with_suffix(".json").write_text(json.dumps(hasil, ensure_ascii=False, indent=2), encoding="utf-8")
        baris = [f"# Uji black box {datetime.now():%Y-%m-%d %H:%M}", "", f"{ringkas}. {durasi:.0f} dtk, model `{os.environ.get('LLM_MODEL', '(dari .env)')}`.",
                 "", "| ID | Fitur | Skenario | Harapan | Hasil aktual | Status |", "| --- | --- | --- | --- | --- | --- |"]
        for h in hasil:
            aktual = h["aktual"].replace("\n", " ").replace("|", "/")
            baris.append(f"| {h['id']} | {h['fitur']} | {h['skenario']} | {h['harapan']} | {aktual} | "
                         f"{h['status']} |")
        nama.with_suffix(".md").write_text("\n".join(baris) + "\n", encoding="utf-8")
        print(f"\n{ringkas}, {durasi:.0f} dtk. Laporan: {nama}.md", flush=True)
        if tahan:
            simrs = mulai(*simrs_args)
            print(f"SIAP {WEB}", flush=True)
            await asyncio.sleep(tahan)
        return 0 if jumlah["Lulus"] == len(hasil) else 1
    finally:
        for p in [simrs, *proses]:
            if p.poll() is None:
                p.terminate()
        for p in [simrs, *proses]:
            p.wait(20)
        server.should_exit = True
        await tugas
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tahan", type=int, default=0, metavar="DETIK")
    ap.add_argument("--paralel", type=int, default=3, help="pertanyaan ke LLM bersamaan (default 3)")
    a = ap.parse_args()
    sys.exit(asyncio.run(jalan(a.tahan, a.paralel)))
