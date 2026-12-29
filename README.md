# drDarsoBot

Chatbot WhatsApp layanan informasi RSUD dr. Darsono Pacitan + admin console web.
Rancangan lengkap: [`drDarsoBot_context.md`](drDarsoBot_context.md) · prototype klik-able: [`wireframe/prototype/`](wireframe/prototype/).

Stack: FastAPI · Jinja2 + htmx 2 + Alpine.js (build CSP) · MariaDB (SQLAlchemy async + asyncmy) · Alembic · uv.

## Mulai development

```bash
uv sync                                              # dependency (versi terkunci di uv.lock)
docker compose -f docker-compose.dev.yml up -d --wait   # MariaDB dev di 127.0.0.1:33081 (db drdarsobot + drdarsobot_test)
cp .env.example .env                                 # isi DATABASE_URL (lihat komentar dev), SECRET_KEY; tambah DEBUG=true dan COOKIE_SECURE=false
uv run alembic upgrade head
uv run python -m app.auth.cli create-user admin --role admin   # password dari prompt
uv run uvicorn app.main:app --reload --port 8037     # http://localhost:8037
```

## Test & lint

```bash
TEST_DATABASE_URL="mysql+asyncmy://drdarsobot:drdarsobot@127.0.0.1:33081/drdarsobot_test" uv run pytest
uv run ruff check .
```

Test suite mengosongkan database yang dipakainya; hanya database bernama `*_test` yang diterima.

## Prototype

Salinan statis tampilan aplikasi dengan data contoh, tayang di <https://zmutclik.github.io/drDarsoBot/>.

```bash
wireframe/start.sh     # http://<ip>:8036/prototype/
# rakit ulang setelah tampilan aplikasi berubah (database *_test dikosongkan)
TEST_DATABASE_URL="mysql+asyncmy://drdarsobot:drdarsobot@127.0.0.1:33081/drdarsobot_test" uv run python wireframe/prototype/build.py
```

## Struktur

| Path | Isi |
|---|---|
| `app/core/` | config, database, templating, error handler, middleware, logging, health |
| `app/auth/` | login, session DB, CSRF, rate limit login, CLI user |
| `app/<menu>/` | menu admin console: `dashboard`, `chats` (Live Chats), `prompts` (Prompt & Info RS), `simulations` (Coba Bot), `devices` (Perangkat), `logs`, `users` (Pengguna) |
| `app/integrations/` | adapter GOWA, LLM, SIMRS (belum dibangun) |
| `prompts/system.md`, `kb/info_rs.md` | system prompt & knowledge base (diedit dari web) |
| `prompts/balasan_cepat.yaml` | template balasan cepat operator |
| `tests/kasus_uji.yaml` | bank kasus uji pemilihan tool |
| `docker-compose.yml`, `deploy/` | production-like (web + nginx; GOWA belum ditambahkan) |
