from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    DEBUG: bool = False
    DATABASE_URL: str                    # mysql+asyncmy://user:pass@host:3306/db
    # Signing saja (token CSRF), bukan kunci enkripsi. Kosong/pendek ditolak saat start, bukan diam-diam dipakai.
    SECRET_KEY: str = Field(min_length=32)

    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 5
    DB_STATEMENT_TIMEOUT: float = 2.5    # engine web (OLTP)

    HOME_PATH: str = "/dashboard"        # tujuan setelah login dan GET /
    DISPLAY_TIMEZONE: str = "Asia/Jakarta"   # hanya untuk tampilan (filter `localtime`); DB tetap UTC

    SESSION_TTL: int = 60 * 60 * 24 * 7          # idle timeout: diperpanjang selama user aktif
    SESSION_MAX_AGE: int = 60 * 60 * 24 * 30     # batas mutlak sejak login (juga max_age cookie)
    COOKIE_SECURE: bool = True
    LOGIN_MAX_FAILURES: int = 5          # per pasangan (username, IP)
    LOGIN_MAX_FAILURES_PER_IP: int = 50  # per IP untuk semua username; longgar agar kantor di balik NAT tidak terblokir
    LOGIN_FAILURE_WINDOW: int = 15 * 60
    PASSWORD_HASH_CONCURRENCY: int = 4   # argon2 paralel per proses; tiap hash ±64 MiB RAM

    # --- WhatsApp / GOWA (drDarsoBot_context.md §3, §11) ---
    # Kosong = semua webhook ditolak 401 (fail closed), bukan diterima tanpa verifikasi.
    WHATSAPP_WEBHOOK_SECRET: str = ""
    GOWA_BASE_URL: str = "http://gowa:3000"
    GOWA_BASIC_AUTH: str = ""            # user:pass
    GOWA_TIMEOUT: float = 5.0
    RATE_LIMIT_PER_MENIT: int = 10       # pesan masuk per nomor per menit; lebihnya diabaikan
    BLOCKED_NUMBERS: str = ""            # dipisah koma, mis. 6281234567890,6289876543210
    DEVICE_LABELS: str = ""              # device_id:Label dipisah koma, mis. info:Info Publik,igd:Hotline IGD
    LOG_RETENSI_HARI: int = 0              # message_log & activity_log; 0 = tidak pernah dihapus
    TAKEOVER_TIMEOUT_MENIT: int = 30     # takeover lepas otomatis setelah operator diam selama ini

    # --- Bot (drDarsoBot_context.md §5, §6, §12) ---
    LLM_BASE_URL: str = "https://generativelanguage.googleapis.com/v1beta/openai/"   # API kompatibel OpenAI
    LLM_API_KEY: str = ""                # kosong = setiap pertanyaan dijawab pesan cadangan
    LLM_MODEL: str = "gemini-2.5-flash"
    LLM_TEMPERATURE: float = 0.2
    LLM_TIMEOUT: float = 20.0            # per panggilan LLM
    RIWAYAT_N_PESAN: int = 10            # pesan sebelumnya (nomor & perangkat yang sama) yang ikut dikirim ke LLM
    SIMRS_MODE: Literal["mock", "live"] = "mock"
    SIMRS_BASE_URL: str = ""
    SIMRS_API_KEY: str = ""
    SIMRS_TIMEOUT: float = 5.0
    CACHE_JADWAL_DETIK: int = 300
    CACHE_KAMAR_DETIK: int = 120
    HOTLINE_IGD: str = ""                # dicantumkan di template darurat & pesan cadangan
    LOKASI_IGD: str = ""                 # mis. "Gedung depan, pintu timur"; opsional
    KATA_KUNCI_DARURAT: str = "sesak nafas,nyeri dada hebat,pendarahan,penurunan kesadaran,luka bakar parah"
    SYSTEM_PROMPT_PATH: str = "prompts/system.md"
    KB_PATH: str = "kb/info_rs.md"
    KASUS_UJI_PATH: str = "tests/kasus_uji.yaml"     # ditambah dari Coba Bot ("Jadikan kasus uji")

    @property
    def kata_kunci_darurat(self) -> list[str]:
        return [k.strip() for k in self.KATA_KUNCI_DARURAT.split(",") if k.strip()]

    @property
    def device_labels(self) -> dict[str, str]:
        pasangan = (x.split(":", 1) for x in self.DEVICE_LABELS.split(",") if ":" in x)
        return {k.strip(): v.strip() for k, v in pasangan if k.strip() and v.strip()}

    @property
    def blocked_numbers(self) -> frozenset[str]:
        return frozenset(n.strip().lstrip("+") for n in self.BLOCKED_NUMBERS.split(",") if n.strip())


settings = Settings()
