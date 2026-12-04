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


async def kirim_teks(
    client: httpx.AsyncClient, *, base_url: str, basic_auth: str, device_id: str, tujuan: str, pesan: str,
    timeout: float,
) -> str | None:
    """POST /send/message lewat perangkat device_id. Mengembalikan message_id WhatsApp bila ada."""
    user, _, password = basic_auth.partition(":")
    try:
        resp = await client.post(
            f"{base_url.rstrip('/')}/send/message",
            json={"phone": tujuan, "message": pesan},
            headers={"X-Device-Id": device_id},
            auth=(user, password) if basic_auth else None,
            timeout=timeout,
        )
    except httpx.HTTPError as err:
        raise GowaError(f"GOWA tidak dapat dihubungi: {type(err).__name__}") from err
    if resp.status_code >= 400:
        raise GowaError(f"GOWA menolak kirim pesan: HTTP {resp.status_code}")
    try:
        return (resp.json().get("results") or {}).get("message_id")
    except ValueError:
        return None
