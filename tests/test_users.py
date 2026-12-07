"""Pengguna: daftar & status, tambah, reset password (buka kunci), nonaktifkan/aktifkan, login akun nonaktif."""
import httpx
from sqlalchemy import select

from app.auth.models import LoginFailure, User, UserSession
from app.core.config import settings
from app.core.database import async_session_factory
from app.logs.models import ActivityLog
from app.main import app
from tests.conftest import htmx_headers, login, make_user


async def masuk(client):
    await make_user("sari")
    return await login(client, "sari")


async def user(username: str) -> User:
    async with async_session_factory() as db:
        return await db.scalar(select(User).where(User.username == username))


async def aksi() -> list[str]:
    async with async_session_factory() as db:
        return list(await db.scalars(select(ActivityLog.aksi).where(ActivityLog.aksi != "login")
                                     .order_by(ActivityLog.id)))


async def coba_login(username: str, password: str) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        token = (await c.get("/login")).cookies.get("login_csrf")
        return await c.post("/login", data={"username": username, "password": password, "csrf_token": token})


async def test_daftar_status(client):
    await make_user("budi")                                       # belum pernah login → Baru
    await make_user("dewi")
    async with async_session_factory() as db, db.begin():
        dewi = await db.scalar(select(User).where(User.username == "dewi"))
        db.add_all([LoginFailure(user_id=dewi.id, ip="10.0.0.9") for _ in range(settings.LOGIN_MAX_FAILURES)])
    await masuk(client)
    t = (await client.get("/pengguna")).text
    assert "3 pengguna" in t and "3 aktif" in t and "(Anda)" in t
    assert ">Aktif<" in t and ">Baru<" in t and ">Terkunci<" in t
    assert t.count(">Nonaktifkan<") == 2                           # akun sendiri tidak punya tombol nonaktifkan


async def test_tambah_pengguna(client):
    csrf = await masuk(client)
    form = (await client.get("/pengguna/tambah", headers=htmx_headers())).text
    assert 'name="ulangi"' in form
    data = {"nama": "Dewi  Lestari", "username": "dewi", "password": "rahasia-123", "ulangi": "rahasia-123"}
    resp = await client.post("/pengguna/tambah", data=data, headers=htmx_headers(csrf))
    assert resp.status_code == 204 and resp.headers["HX-Redirect"] == "/pengguna"
    dewi = await user("dewi")
    assert (dewi.nama, dewi.role, dewi.aktif, dewi.login_terakhir) == ("Dewi Lestari", "admin", True, None)
    assert await aksi() == ["tambah_pengguna"]
    assert (await coba_login("dewi", "rahasia-123")).status_code == 303
    assert (await user("dewi")).login_terakhir is not None


async def test_tambah_ditolak(client):
    csrf = await masuk(client)
    salah = [({"nama": "", "username": "a1"}, "Nama lengkap wajib"),
             ({"username": "Dewi L"}, "Username 2–30"),
             ({"username": "sari"}, "sudah dipakai"),
             ({"password": "pendek", "ulangi": "pendek"}, "minimal"),
             ({"ulangi": "lain-lagi-123"}, "tidak sama")]
    for ubah, pesan in salah:
        data = {"nama": "Dewi", "username": "dewi", "password": "rahasia-123", "ulangi": "rahasia-123"} | ubah
        resp = await client.post("/pengguna/tambah", data=data, headers=htmx_headers(csrf))
        assert resp.status_code == 422 and pesan in resp.text, ubah
        assert "rahasia-123" not in resp.text                     # password tidak dikembalikan ke form
    assert await user("dewi") is None


async def test_reset_password_buka_kunci_dan_cabut_sesi(client):
    csrf = await masuk(client)
    await make_user("budi", password="lama-password")
    budi = await user("budi")
    async with async_session_factory() as db, db.begin():
        db.add_all([LoginFailure(user_id=budi.id, ip="10.0.0.9") for _ in range(settings.LOGIN_MAX_FAILURES + 1)])
    resp = await client.post(f"/pengguna/{budi.id}/reset", data={"password": "baru-123456", "ulangi": "x"},
                             headers=htmx_headers(csrf))
    assert resp.status_code == 422 and "tidak sama" in resp.text
    resp = await client.post(f"/pengguna/{budi.id}/reset", data={"password": "baru-123456", "ulangi": "baru-123456"},
                             headers=htmx_headers(csrf))
    assert resp.headers["HX-Redirect"] == "/pengguna"
    async with async_session_factory() as db:
        assert await db.scalar(select(LoginFailure).where(LoginFailure.user_id == budi.id)) is None
    assert (await coba_login("budi", "baru-123456")).status_code == 303
    assert await aksi() == ["reset_password"]


async def test_reset_password_sendiri_ke_login(client):
    csrf = await masuk(client)
    sari = await user("sari")
    resp = await client.post(f"/pengguna/{sari.id}/reset", data={"password": "baru-123456", "ulangi": "baru-123456"},
                             headers=htmx_headers(csrf))
    assert resp.headers["HX-Redirect"] == "/login"


async def test_nonaktifkan_dan_aktifkan(client):
    csrf = await masuk(client)
    await make_user("budi")
    budi = await user("budi")
    assert (await coba_login("budi", "s3cret-pass")).status_code == 303   # punya sesi aktif
    resp = await client.post(f"/pengguna/{budi.id}/aktif", data={"aktif": "false"}, headers=htmx_headers(csrf))
    assert resp.status_code == 204
    async with async_session_factory() as db:
        assert await db.scalar(select(UserSession).where(UserSession.user_id == budi.id)) is None
    ditolak = await coba_login("budi", "s3cret-pass")
    assert ditolak.status_code == 403 and "dinonaktifkan" in ditolak.text
    assert (await coba_login("budi", "salah-password")).status_code == 400    # status tidak bocor tanpa password
    t = (await client.get("/pengguna")).text
    assert 'class="dim"' in t and ">Nonaktif<" in t and "1 aktif" in t
    await client.post(f"/pengguna/{budi.id}/aktif", data={"aktif": "true"}, headers=htmx_headers(csrf))
    assert (await coba_login("budi", "s3cret-pass")).status_code == 303
    assert await aksi() == ["nonaktifkan_pengguna", "aktifkan_pengguna"]


async def test_tidak_bisa_nonaktifkan_diri_sendiri(client):
    csrf = await masuk(client)
    sari = await user("sari")
    resp = await client.post(f"/pengguna/{sari.id}/aktif", data={"aktif": "false"}, headers=htmx_headers(csrf))
    assert resp.status_code == 422 and resp.headers["HX-Retarget"] == "#toast"
    assert (await user("sari")).aktif is True


async def test_pengguna_tidak_ada_404(client):
    csrf = await masuk(client)
    assert (await client.get("/pengguna/999999/reset", headers=htmx_headers())).status_code == 404
    resp = await client.post("/pengguna/999999/aktif", data={"aktif": "false"}, headers=htmx_headers(csrf))
    assert resp.status_code == 404


async def ganti(client, csrf, lama, baru, ulangi=None):
    return await client.post("/akun/password", data={"csrf_token": csrf, "lama": lama, "password": baru,
                                                      "ulangi": baru if ulangi is None else ulangi})


async def test_ganti_password_sendiri(client):
    csrf = await masuk(client)
    assert 'name="lama"' in (await client.get("/akun/password")).text
    resp = await ganti(client, csrf, "salah-password", "baru-123456")
    assert resp.status_code == 422 and "Password saat ini salah" in resp.text
    resp = await ganti(client, csrf, "s3cret-pass", "baru-123456", "lain-123456")
    assert resp.status_code == 422 and "tidak sama" in resp.text
    resp = await ganti(client, csrf, "s3cret-pass", "s3cret-pass")
    assert resp.status_code == 422 and "berbeda" in resp.text

    lain = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    await login(lain, "sari")                                       # sesi di perangkat lain
    resp = await ganti(client, csrf, "s3cret-pass", "baru-123456")
    assert resp.status_code == 200 and "berhasil diganti" in resp.text
    assert (await client.get("/akun/password")).status_code == 200          # sesi ini tetap login (cookie baru)
    assert (await lain.get("/akun/password", follow_redirects=False)).status_code in (303, 401)   # sesi lain dicabut
    await lain.aclose()
    assert (await coba_login("sari", "baru-123456")).status_code == 303
    assert "ganti_password" in await aksi()


async def test_ganti_password_tebakan_berulang_dikunci(client):
    csrf = await masuk(client)
    for _ in range(settings.LOGIN_MAX_FAILURES):
        assert (await ganti(client, csrf, "tebak-salah", "baru-123456")).status_code == 422
    resp = await ganti(client, csrf, "tebak-salah", "baru-123456")
    assert resp.status_code == 303 and resp.headers["location"] == "/login"
    assert (await client.get("/akun/password", follow_redirects=False)).status_code in (303, 401)


async def test_bar_atas_menampilkan_nama(client):
    csrf = await masuk(client)
    assert '<span class="px-user" title="sari">sari</span>' in (await client.get("/pengguna")).text   # nama kosong
    data = {"nama": "Dewi Lestari", "username": "dewi", "password": "rahasia-123", "ulangi": "rahasia-123"}
    await client.post("/pengguna/tambah", data=data, headers=htmx_headers(csrf))
    await login(client, "dewi", "rahasia-123")
    t = (await client.get("/log?tab=aktivitas")).text
    assert '<span class="px-user" title="dewi">Dewi Lestari</span>' in t
    assert "<td>Dewi Lestari</td>" in t                                  # kolom Pengguna di Log Aktivitas
