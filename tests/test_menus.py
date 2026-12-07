import httpx
import pytest

from app.core.dependencies import get_http_client
from app.main import app
from tests.conftest import login, make_user


@pytest.fixture(autouse=True)
def gowa_tidak_terjangkau():
    """Menu Perangkat memanggil GOWA; di sini cukup dipastikan halaman tetap tampil saat GOWA mati."""
    def mati(request):
        raise httpx.ConnectError("tidak ada GOWA di test")
    c = httpx.AsyncClient(transport=httpx.MockTransport(mati))
    app.dependency_overrides[get_http_client] = lambda: c
    yield
    app.dependency_overrides.pop(get_http_client, None)

MENUS = ["/dashboard", "/live-chats", "/prompt", "/coba-bot", "/perangkat", "/log", "/pengguna"]


@pytest.mark.parametrize("path", MENUS)
async def test_menu_requires_login(client, path):
    resp = await client.get(path)
    assert resp.status_code in (303, 401)


async def test_all_menus_render_with_active_nav(client):
    await make_user()
    await login(client)
    for path in MENUS:
        resp = await client.get(path)
        assert resp.status_code == 200, path
        assert f'href="{path}" class="on"' in resp.text
        assert 'action="/logout"' in resp.text


async def test_root_redirects_to_dashboard(client):
    resp = await client.get("/")
    assert resp.status_code == 303 and resp.headers["location"] == "/dashboard"


async def test_topbar_shows_username(client):
    await make_user("sari")
    await login(client, "sari")
    page = (await client.get("/dashboard")).text
    assert '<span class="px-user" title="sari">sari</span>' in page
    assert (await client.get("/akun/password")).status_code == 200
