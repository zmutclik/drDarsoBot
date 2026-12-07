"""Adapter REST GOWA (go-whatsapp-web-multidevice). Tanpa akses DB; kredensial tidak pernah dicatat di log."""
import hashlib
import hmac

import httpx


class GowaError(Exception):
    pass


def verifikasi_signature(body: bytes, header: str | None, secret: str) -> bool:
    """X-Hub-Signature-256: "sha256=<hex HMAC-SHA256 dari body mentah>". Secret kosong selalu ditolak."""
    if not secret or not header or not header.startswith("sha256="):
        return False
    expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header.removeprefix("sha256="), expected)


async def _post(
    client: httpx.AsyncClient, path: str, *, base_url: str, basic_auth: str, device_id: str, body: dict,
    timeout: float, aksi: str,
) -> httpx.Response:
    user, _, password = basic_auth.partition(":")
    try:
        resp = await client.post(
            f"{base_url.rstrip('/')}{path}", json=body, headers={"X-Device-Id": device_id},
            auth=(user, password) if basic_auth else None, timeout=timeout,
        )
    except httpx.HTTPError as err:
        raise GowaError(f"GOWA tidak dapat dihubungi: {type(err).__name__}") from err
    if resp.status_code >= 400:
        raise GowaError(f"GOWA menolak {aksi}: HTTP {resp.status_code}")
    return resp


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
