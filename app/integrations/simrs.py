"""Adapter REST API SIMRS (mode live). Tanpa akses DB; API key tidak pernah dicatat.

Endpoint (drDarsoBot_context.md §6): GET /api/jadwal-dokter?poli=&dokter=&hari= dan
GET /api/kamar/ketersediaan?kelas_kamar=. Response berupa list objek, atau {"data": [...]}.
"""
import httpx

ENDPOINT_JADWAL = "/api/jadwal-dokter"
ENDPOINT_KAMAR = "/api/kamar/ketersediaan"


class SimrsError(Exception):
    pass


async def ambil_list(
    client: httpx.AsyncClient, *, base_url: str, api_key: str, endpoint: str, params: dict[str, str],
    timeout: float,
) -> list[dict]:
    if not base_url:
        raise SimrsError("SIMRS_BASE_URL belum diisi")
    try:
        resp = await client.get(
            f"{base_url.rstrip('/')}{endpoint}", params=params, headers={"X-API-KEY": api_key}, timeout=timeout,
        )
    except httpx.HTTPError as err:
        raise SimrsError(f"SIMRS tidak dapat dihubungi: {type(err).__name__}") from err
    if resp.status_code >= 400:
        raise SimrsError(f"SIMRS menolak permintaan: HTTP {resp.status_code}")
    try:
        data = resp.json()
    except ValueError as err:
        raise SimrsError("Respons SIMRS bukan JSON") from err
    if isinstance(data, dict):
        data = data.get("data")
    if not isinstance(data, list) or not all(isinstance(x, dict) for x in data):
        raise SimrsError("Format respons SIMRS tidak dikenali")
    return data
