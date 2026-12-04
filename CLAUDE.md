# drDarsoBot — catatan untuk Claude

- Rancangan produk: `drDarsoBot_context.md` (sumber kebenaran fitur). UI acuan: `wireframe/prototype/*.html`.
- Arsitektur kode mengikuti skill `fullstack-architecture` (FastAPI + HTMX + Alpine CSP + MariaDB). Muat skill itu
  sebelum menambah domain, endpoint, migrasi, atau template.
- Bahasa: UI, komentar, dan dokumen dalam Bahasa Indonesia.

## Keputusan yang menyimpang dari dokumen awal
- Database **MariaDB**, bukan SQLite (dipilih 2026-12-04 agar memakai template teruji). Sesi login di tabel
  `user_sessions`, bukan cookie bertanda tangan.
- Template auth punya kolom `role` (`user`/`admin`), sedangkan rancangan menyebut tanpa role. Belum diputuskan:
  sementara semua akun dibuat `--role admin`.
- Tabel `users` template belum punya kolom rancangan (`nama`, `aktif`, `login_terakhir`, ...). Tambahkan lewat
  migrasi saat membangun menu Pengguna; lockout 15 menit/5× sudah ditangani `login_failures`.

## Perintah
- Dev DB: `docker compose -f docker-compose.dev.yml up -d --wait` (127.0.0.1:33081, user/pass `drdarsobot`)
- Test: `TEST_DATABASE_URL="mysql+asyncmy://drdarsobot:drdarsobot@127.0.0.1:33081/drdarsobot_test" uv run pytest`
- Lint: `uv run ruff check .`
- Dev server: `uv run uvicorn app.main:app --reload --port 8037` (port 8036 dipakai prototype)

## Status
- Kerangka 7 menu admin console = halaman placeholder (`app/<menu>/`), belum ada fitur.
- Urutan berikutnya (konteks §9): 1) webhook GOWA (HMAC, dedup, multi-nomor) → 2) bot (LLM + 3 tool, mock SIMRS,
  filter darurat) → 3) isi menu admin console.
- `prompts/` dan `kb/` diedit dari web: di production perlu volume (Dockerfile belum menyalinnya).
- Di host dev sudah ada container GOWA `whatsapp` (port 3000) yang bisa dipakai untuk uji webhook.
