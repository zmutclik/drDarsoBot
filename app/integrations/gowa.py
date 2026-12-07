"""Adapter REST GOWA (go-whatsapp-web-multidevice). Tanpa akses DB; kredensial tidak pernah dicatat di log."""
import hashlib
import hmac
from urllib.parse import quote

import httpx


class GowaError(Exception):
    def __init__(self, pesan: str, kode: str | None = None):
        super().__init__(pesan)
        self.kode = kode          # "code" dari JSON error GOWA, mis. ALREADY_LOGGED_IN


def verifikasi_signature(body: bytes, header: str | None, secret: str) -> bool:
    """X-Hub-Signature-256: "sha256=<hex HMAC-SHA256 dari body mentah>". Secret kosong selalu ditolak."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256="), expected)


async def _request(
    client: httpx.AsyncClient, method: str, path: str, *, base_url: str, basic_auth: str, timeout: float,
    aksi: str, device_id: str | None = None, body: dict | None = None,
) -> httpx.Response:
    user, _, password = basic_auth.partition(":")
    try:
        resp = await client.request(
            method, f"{base_url.rstrip('/')}{path}", json=body,
            headers={"X-Device-Id": device_id} if device_id else None,
            auth=(user, password) if basic_auth else None, timeout=timeout,
        )
    except httpx.HTTPError as err:
        raise GowaError(f"GOWA tidak dapat dihubungi: {type(err).__name__}") from err
    if resp.status_code >= 400:
        try:
            kode = resp.json().get("code")
        except (ValueError, AttributeError):
            kode = None
        raise GowaError(f"GOWA menolak {aksi}: HTTP {resp.status_code}", kode=kode)
    return resp


async def _post(
    client: httpx.AsyncClient, path: str, *, base_url: str, basic_auth: str, device_id: str, body: dict,
    timeout: float, aksi: str,
) -> httpx.Response:
    return await _request(client, "POST", path, base_url=base_url, basic_auth=basic_auth, timeout=timeout,
                          aksi=aksi, device_id=device_id, body=body)


def _results(resp: httpx.Response):
    try:
        return resp.json().get("results")
    except (ValueError, AttributeError) as err:
        raise GowaError("Respons GOWA bukan JSON") from err


async def kirim_teks(
    client: httpx.AsyncClient, *, base_url: str, basic_auth: str, device_id: str, tujuan: str, pesan: str,
    timeout: float,
) -> str | None:
    """POST /send/message lewat perangkat device_id. Mengembalikan message_id WhatsApp bila ada."""
    resp = await _post(client, "/send/message", base_url=base_url, basic_auth=basic_auth, device_id=device_id,
                       body={"phone": tujuan, "message": pesan}, timeout=timeout, aksi="kirim pesan")
    try:
        return (resp.json().get("results") or {}).get("message_id")
    except ValueError:
        return None


async def set_mengetik(
    client: httpx.AsyncClient, *, base_url: str, basic_auth: str, device_id: str, tujuan: str, aktif: bool,
    timeout: float,
) -> None:
    """POST /send/chat-presence: indikator "sedang mengetik…" di chat tujuan. WhatsApp menghapusnya sendiri
    ±25 detik setelah `start` terakhir, atau saat pesan terkirim."""
    await _post(client, "/send/chat-presence", base_url=base_url, basic_auth=basic_auth, device_id=device_id,
                body={"phone": tujuan, "action": "start" if aktif else "stop"}, timeout=timeout,
                aksi="indikator mengetik")


# ---------- Perangkat (menu Perangkat). device_id masuk ke path URL: selalu di-encode. ----------

def _id(device_id: str) -> str:
    return quote(device_id, safe="")


async def daftar_perangkat(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float) -> list[dict]:
    """GET /devices → [{"id", "display_name", "state" (logged_in|disconnected|...), "jid", "created_at"}]."""
    resp = await _request(client, "GET", "/devices", base_url=base_url, basic_auth=basic_auth, timeout=timeout,
                          aksi="daftar perangkat")
    hasil = _results(resp) or []
    return [d for d in hasil if isinstance(d, dict) and d.get("id")]


async def tambah_perangkat(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float,
                           device_id: str) -> None:
    await _request(client, "POST", "/devices", base_url=base_url, basic_auth=basic_auth, timeout=timeout,
                   aksi="tambah perangkat", body={"device_id": device_id})


async def minta_qr(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float,
                   device_id: str) -> tuple[str, int]:
    """GET /devices/{id}/login → (nama file PNG QR di /statics/qrcode/, masa berlaku detik)."""
    resp = await _request(client, "GET", f"/devices/{_id(device_id)}/login", base_url=base_url,
                          basic_auth=basic_auth, timeout=timeout, aksi="login perangkat")
    hasil = _results(resp) or {}
    nama = str(hasil.get("qr_link") or "").rsplit("/", 1)[-1]
    if not nama:
        raise GowaError("GOWA tidak memberi QR")
    return nama, int(hasil.get("qr_duration") or 30)


async def ambil_qr(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float, nama: str) -> bytes:
    """Gambar QR diambil lewat backend: REST GOWA hanya terjangkau dari jaringan internal."""
    resp = await _request(client, "GET", f"/statics/qrcode/{quote(nama, safe='')}", base_url=base_url,
                          basic_auth=basic_auth, timeout=timeout, aksi="ambil QR")
    return resp.content


async def logout_perangkat(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float,
                           device_id: str) -> None:
    await _request(client, "POST", f"/devices/{_id(device_id)}/logout", base_url=base_url,
                   basic_auth=basic_auth, timeout=timeout, aksi="logout perangkat")


async def status_perangkat(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float,
                           device_id: str) -> dict:
    """GET /devices/{id}/status → {"is_connected": bool, "is_logged_in": bool}."""
    resp = await _request(client, "GET", f"/devices/{_id(device_id)}/status", base_url=base_url,
                          basic_auth=basic_auth, timeout=timeout, aksi="status perangkat")
    return _results(resp) or {}


async def minta_kode(client: httpx.AsyncClient, *, base_url: str, basic_auth: str, timeout: float,
                     device_id: str, nomor: str) -> str:
    """POST /devices/{id}/login/code?phone=628… → kode pairing 8 karakter. WhatsApp di HP `nomor` menampilkan
    notifikasi; pengguna memasukkan kode lewat Perangkat tertaut → Tautkan dengan nomor telepon."""
    resp = await _request(client, "POST", f"/devices/{_id(device_id)}/login/code?phone={quote(nomor, safe='')}",
                          base_url=base_url, basic_auth=basic_auth, timeout=timeout, aksi="login dengan kode")
    kode = str((_results(resp) or {}).get("pair_code") or "")
    if not kode:
        raise GowaError("GOWA tidak memberi kode pairing")
    return kode
