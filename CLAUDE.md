# drDarsoBot — catatan untuk Claude

- Rancangan produk: `drDarsoBot_context.md` (sumber kebenaran fitur). `wireframe/prototype/` = salinan statis
  aplikasi (GitHub Pages), dihasilkan `wireframe/prototype/build.py` dari template `app/`: jangan disunting tangan,
  rakit ulang setelah tampilan berubah (perintah di README).
- Arsitektur kode mengikuti skill `fullstack-architecture` (FastAPI + HTMX + Alpine CSP + MariaDB). Muat skill itu
  sebelum menambah domain, endpoint, migrasi, atau template.
- Bahasa: UI, komentar, dan dokumen dalam Bahasa Indonesia.

## Keputusan yang menyimpang dari dokumen awal
- Database **MariaDB**, bukan SQLite (dipilih 2026-12-04 agar memakai template teruji). Sesi login di tabel
  `user_sessions`, bukan cookie bertanda tangan.
- Template auth punya kolom `role` (`user`/`admin`), sedangkan rancangan menyebut tanpa role. Belum diputuskan:
  sementara semua akun dibuat `--role admin`.
- Tabel `users` diberi kolom `nama`, `aktif`, `login_terakhir` (menu Pengguna). Akun dari web dibuat role `admin`
  (`users/service.ROLE_BARU`). "Terkunci" = hitungan `login_failures` per (user, IP) ≥ batas; reset password membukanya.

## Perintah
- Dev DB: `docker compose -f docker-compose.dev.yml up -d --wait` (127.0.0.1:33081, user/pass `drdarsobot`)
- Bank kasus uji bot (LLM asli): `uv run python -m app.bot.uji --ulang 3`
- Test: `TEST_DATABASE_URL="mysql+asyncmy://drdarsobot:drdarsobot@127.0.0.1:33081/drdarsobot_test" uv run pytest`
- Lint: `uv run ruff check .`
- Dev server: `uv run uvicorn app.main:app --reload --port 8037` (port 8036 dipakai prototype)
- Worker (addon jobs, wajib untuk balasan WA): `uv run python -m app.jobs.worker`
- GOWA dev khusus drDarsoBot: `docker compose -f docker-compose.dev.yml --profile gowa up -d` (container
  `drdarsobot-gowa`, port 3001, network host, webhook → 127.0.0.1:8037; kredensial `GOWA_BASIC_AUTH` di `.env`)

## Status
- Kerangka 7 menu admin console (`app/<menu>/`); yang sudah berisi fitur: **Live Chats**, **Coba Bot**, **Prompt & Info RS**, **Perangkat**, **Log**, **Pengguna**, **Dashboard** (tahap 3 selesai).
- Tahap 1 selesai (2026-12-05): `POST /api/webhook/gowa` (domain `app/webhook/`) → HMAC raw body, filter (event
  selain `message`, `is_from_me`, grup/status/saluran, non-teks), nomor diblokir, rate limit per nomor (dihitung di DB),
  dedup `(device_id, wa_message_id)` → tabel `percakapan` + job `webhook.balas_pesan` (outbox, addon jobs) → worker
  kirim via `app/integrations/gowa.py` dengan `X-Device-Id` = perangkat penerima. Path di bawah `/api/` agar 401 dijawab JSON (di luar `/api/`, 401 dialihkan ke `/login`).
- `device_id` = `session_id` (slot GOWA) bila ada, selain itu JID perangkat. **Terverifikasi ke GOWA asli
  (2026-12-07, GOWA dashboard v1.12.0)**: webhook HMAC lolos, `X-Device-Id` = ID perangkat (mis. `Dek Gagak`) dan
  `phone` berformat JID diterima `/send/message` (HTTP 200, balasan sampai di WA).
- Tahap 2 selesai (2026-12-07): domain `app/bot/` (tanpa router). `service.jawab()` = filter darurat (kata kunci,
  tanpa LLM) → LLM (`app/integrations/llm.py`, OpenAI-compatible via httpx, maks. 3 panggilan, panggilan terakhir
  tanpa tools) + 3 tool (`tools.py`) → format WhatsApp; LLM gagal / `LLM_API_KEY` kosong → `pesan_cadangan()`.
  Tidak menyentuh DB, dipakai juga oleh Coba Bot nanti. SIMRS mock/live + cache memori per proses (`bot/simrs.py`;
  SIMRS gagal → cache basi = status `cache`, tanpa cache = status `error`/`simrs`). `prompts/system.md` & `kb/info_rs.md`
  dibaca ulang bila mtime berubah. Tabel `message_log` (nomor = HMAC `SECRET_KEY`, `percakapan_id` = baris balasan).
  Takeover belum dicek di `webhook/tasks.py` (TODO tahap 3).
- Tahap 3 berjalan. Live Chats selesai (2026-12-07, `app/chats/`): tabel `takeover` (UNIQUE `(device_id, nomor_wa,
  aktif)`, `aktif` NULL = selesai; lepas otomatis = kondisi `takeover_aktif()` + maintenance), `perhatian` (dibuat
  worker saat darurat / status error), `activity_log` (`app/logs/service.catat`). Worker diam saat takeover kecuali
  darurat. Polling htmx tiap 4–5 dtk; server jawab 204 bila versi sama. Filter Jinja `nomor`, `nomor_samaran`,
  `perangkat` (`DEVICE_LABELS`) di `app/core/format.py`.
- Coba Bot selesai (2026-12-07, `app/simulations/`): riwayat simulasi = message_log `device_id="simulasi"`, nomor
  `simulasi:<user_id>:<sesi>` (sesi 16 hex di URL `?sesi=`), tanpa tabel baru. Inspektur dari `detail_json`;
  pemeriksaan otomatis di `app/bot/cek.py` (cek data & guardrail, dipakai lagi oleh skrip uji tahap 4).
  "Jadikan kasus uji" menambah ke `KASUS_UJI_PATH` (format riwayat `[{role, teks}]`).
- Prompt & Info RS selesai (2026-12-07, `app/prompts/`): simpan = cek versi (8 hex SHA-256 isi) → cadangan isi lama
  `<nama>.YYYYMMDD-HHMMSS.bak` di folder yang sama → tulis atomik; pulihkan juga mencadangkan dulu. Siapa/kapan di
  tabel `riwayat_berkas` + activity_log. `*.bak` di-.gitignore.
- Perangkat selesai (2026-12-07, `app/devices/`): daftar & status dari GOWA `GET /devices` (state `logged_in` =
  terhubung), QR via `GET /devices/{id}/login` (gambar di-proxy `/perangkat/qr/<nama>`), logout `POST
  /devices/{id}/logout`, tambah `POST /devices {"device_id"}`. Tabel `device_events`; maintenance
  `pantau_perangkat` (ctx maintenance kini punya `http`) mencatat perubahan status ±60 dtk.
- Log selesai (2026-12-07, `app/logs/`): tab Log Pesan (filter tanggal lokal/perangkat/status/tool, termasuk
  "filter darurat" & "tanpa tool" via JSON_CONTAINS; 50 baris/halaman, offset) & Log Aktivitas; hanya baca. Login
  kini dicatat (`auth/service.login`, detail IP). Maintenance `hapus_log_lama` sesuai `LOG_RETENSI_HARI` (0 = simpan).
- Pengguna selesai (2026-12-07, `app/users/`): tambah (modal tanpa JS: checkbox `.tg`), reset password (cabut sesi,
  buka kunci; reset akun sendiri → /login), nonaktifkan/aktifkan (cabut sesi; login nonaktif → 403 hanya setelah
  password benar; `get_current_user` juga menolak user nonaktif). Tanpa hapus. CLI `create-user --nama`.
  `/akun/password` (ganti password sendiri): password lama salah dihitung ke `login_failures`; lewat batas → sesi
  dicabut. Sukses → semua sesi dicabut lalu sesi baru dibuat untuk browser ini.
- Dashboard selesai (2026-12-07, `app/dashboard/`): dihitung dari tabel yang ada (simulasi tidak dihitung), batas hari
  = `DISPLAY_TIMEZONE`; "Hari ini" dibandingkan dengan hari yang sama minggu lalu s/d jam yang sama. Grafik = SVG
  (CSP melarang `style` inline). Indeks baru `ix_percakapan_waktu`. Polling htmx tiap 30 dtk (`hx-select`).
- Tahap 4 berjalan. Bank kasus uji (2026-12-07): `tests/kasus_uji.yaml` (40 kasus: jadwal, kamar, info, multi,
  lanjutan, sapaan, guardrail, darurat, api_gagal) + skrip `uv run python -m app.bot.uji [--ulang N] [--id ..]`
  (`app/bot/uji.py`): LLM asli + SIMRS mock; metrik P/R/F1 per tool + "tanpa tool", confusion matrix, argumen,
  anti-halusinasi & guardrail (`app/bot/cek.py`). Laporan `hasil_uji/*.md|json` (di-.gitignore).
  Hasil awal (3 ulangan): lulus 116/120, micro F1 0,975; kegagalan nyata: "matur nuwun" memicu `get_info_rs`.
- Berikutnya: skenario black box & UAT (tahap 4), lalu tahap 5 (deployment).
- `prompts/` dan `kb/` diedit dari web: di production perlu volume (Dockerfile belum menyalinnya).
- Container GOWA `whatsapp` (port 3000) di host dev **dipakai klien lain** (perangkat `wagw-*`): jangan ubah
  konfigurasinya tanpa izin user. GOWA dev drDarsoBot = `drdarsobot-gowa` (profile `gowa`); production belum ada di `docker-compose.yml`.
