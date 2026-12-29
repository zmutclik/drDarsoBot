"""API SIMRS dummy lewat adapter asli (app/integrations/simrs.py): kontrak & filternya sama dengan mock."""
import httpx
import pytest

from app.bot.simrs import _mock
from app.integrations.simrs import ENDPOINT_JADWAL, ENDPOINT_KAMAR, SimrsError, ambil_list
from simrs_dummy.main import app


async def ambil(endpoint, params, api_key="kunci-uji"):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app)) as c:
        return await ambil_list(c, base_url="http://simrs.dummy", api_key=api_key, endpoint=endpoint, params=params,
                                timeout=5)


@pytest.fixture(autouse=True)
def kunci(monkeypatch):
    monkeypatch.setenv("SIMRS_DUMMY_API_KEY", "kunci-uji")


@pytest.mark.parametrize("endpoint, params", [
    (ENDPOINT_JADWAL, {}),
    (ENDPOINT_JADWAL, {"poli": "Poli Anak"}),
    (ENDPOINT_JADWAL, {"poli": "anak", "hari": "Rabu"}),
    (ENDPOINT_JADWAL, {"dokter": "dr. Budi"}),
    (ENDPOINT_JADWAL, {"poli": "Jantung"}),
    (ENDPOINT_KAMAR, {}),
    (ENDPOINT_KAMAR, {"kelas_kamar": "kelas 3"}),
    (ENDPOINT_KAMAR, {"kelas_kamar": "vip"}),
])
async def test_sama_dengan_mock(endpoint, params):
    assert await ambil(endpoint, params) == _mock(endpoint, params)


async def test_kunci_salah_atau_belum_diatur_ditolak(monkeypatch):
    with pytest.raises(SimrsError, match="401"):
        await ambil(ENDPOINT_KAMAR, {}, api_key="salah")
    monkeypatch.setenv("SIMRS_DUMMY_API_KEY", "")
    with pytest.raises(SimrsError, match="401"):
        await ambil(ENDPOINT_KAMAR, {}, api_key="")
