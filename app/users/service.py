"""Pengguna (drDarsoBot_context.md §7 menu 6): tambah, reset password, nonaktifkan/aktifkan. Tanpa hapus agar
activity log tetap utuh; akun sendiri tidak bisa dinonaktifkan.

Role belum diputuskan (CLAUDE.md): semua akun dari web dibuat `admin`, seperti akun dari CLI."""
import re
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import service as auth
from app.auth.models import LoginFailure, User, UserSession
from app.core.config import settings
from app.core.database import db_now_plus
from app.logs.service import catat

RE_USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{1,29}$")
ROLE_BARU = "admin"


class TidakValid(Exception):
    def __init__(self, pesan: str, kolom: str = ""):
        super().__init__(pesan)
        self.pesan, self.kolom = pesan, kolom


@dataclass(frozen=True)
class Baris:
    id: int
    nama: str
    username: str
    aktif: bool
    login_terakhir: datetime | None
    terkunci: bool

    @property
    def status(self) -> str:
        if not self.aktif:
            return "nonaktif"
        if self.terkunci:
            return "terkunci"
        return "baru" if self.login_terakhir is None else "aktif"


async def daftar(db: AsyncSession) -> list[Baris]:
    # Terkunci = gagal login ≥ batas dari satu IP dalam jendela waktu (sama dengan aturan di auth.login)
    gagal = (select(LoginFailure.user_id, func.count().label("n"))
             .where(LoginFailure.user_id.is_not(None),
                    LoginFailure.created_at > db_now_plus(-settings.LOGIN_FAILURE_WINDOW))
             .group_by(LoginFailure.user_id, LoginFailure.ip).subquery())
    terkunci = set(await db.scalars(select(gagal.c.user_id).where(gagal.c.n >= settings.LOGIN_MAX_FAILURES)))
    users = await db.scalars(select(User).order_by(User.aktif.desc(), User.nama, User.username))
    return [Baris(u.id, u.nama, u.username, u.aktif, u.login_terakhir, u.id in terkunci) for u in users]


def _cek_password(password: str, ulangi: str) -> None:
    try:
        auth.validate_password(password)
    except auth.InvalidPassword as err:
        raise TidakValid(str(err), "password") from None
    if password != ulangi:
        raise TidakValid("Ulangi password tidak sama.", "ulangi")


async def tambah(db: AsyncSession, admin_id: int, nama: str, username: str, password: str, ulangi: str) -> None:
    nama, username = " ".join(nama.split()), username.strip()
    if not nama:
        raise TidakValid("Nama lengkap wajib diisi.", "nama")
    if not RE_USERNAME.match(username):
        raise TidakValid("Username 2–30 karakter: huruf kecil, angka, titik, - atau _, tanpa spasi.", "username")
    _cek_password(password, ulangi)
    async with db.begin():
        ada = await db.scalar(select(User.id).where(User.username == username))
    if ada:
        raise TidakValid(f"Username \"{username}\" sudah dipakai.", "username")
    await auth.create_user(db, username, password, role=ROLE_BARU, nama=nama)
    async with db.begin():
        catat(db, admin_id, "tambah_pengguna", f"{nama} ({username})")


async def _ambil(db: AsyncSession, user_id: int) -> User:
    async with db.begin():
        user = await db.get(User, user_id)
    if user is None:
        raise LookupError
    return user


async def reset_password(db: AsyncSession, admin_id: int, user_id: int, password: str, ulangi: str) -> User:
    """Juga membuka kunci login (hapus login_failures) dan mencabut semua session pengguna itu."""
    user = await _ambil(db, user_id)
    _cek_password(password, ulangi)
    await auth.change_password(db, user.id, password)
    async with db.begin():
        await db.execute(delete(LoginFailure).where(LoginFailure.user_id == user.id))
        catat(db, admin_id, "reset_password", f"{user.nama or user.username} ({user.username})")
    return user


async def atur_aktif(db: AsyncSession, admin_id: int, user_id: int, aktif: bool) -> User:
    if user_id == admin_id and not aktif:
        raise TidakValid("Akun sendiri tidak bisa dinonaktifkan.")
    user = await _ambil(db, user_id)
    async with db.begin():
        await db.execute(update(User).where(User.id == user.id).values(aktif=aktif))
        if not aktif:
            await db.execute(delete(UserSession).where(UserSession.user_id == user.id))
        catat(db, admin_id, "aktifkan_pengguna" if aktif else "nonaktifkan_pengguna",
              f"{user.nama or user.username} ({user.username})")
    return user


async def ambil(db: AsyncSession, user_id: int) -> User:
    return await _ambil(db, user_id)


class PasswordLamaSalah(TidakValid):
    pass


async def ganti_password_sendiri(db: AsyncSession, user_id: int, ip: str, lama: str, baru: str, ulangi: str) -> None:
    """Ganti password akun sendiri (/akun/password). Password lama salah dihitung sebagai gagal login
    (login_failures per user+IP), sehingga form ini tidak bisa dipakai menebak password dari sesi yang dicuri.
    Semua session dicabut (change_password); pemanggil membuat session baru."""
    async with db.begin():
        user = await db.get(User, user_id)
    if user is None:
        raise LookupError
    if not await auth.verify_password(user.password_hash, lama):
        ip = auth.rate_limit_key(ip)
        async with db.begin():
            db.add(LoginFailure(user_id=user.id, ip=ip))
        async with db.begin():
            gagal = await db.scalar(select(func.count()).select_from(LoginFailure).where(
                LoginFailure.user_id == user.id, LoginFailure.ip == ip,
                LoginFailure.created_at > db_now_plus(-settings.LOGIN_FAILURE_WINDOW)))
        if gagal > settings.LOGIN_MAX_FAILURES:
            raise auth.TooManyAttempts
        raise PasswordLamaSalah("Password saat ini salah.", "lama")
    _cek_password(baru, ulangi)
    if baru == lama:
        raise TidakValid("Password baru harus berbeda dari password saat ini.", "password")
    await auth.change_password(db, user.id, baru)
    async with db.begin():
        catat(db, user.id, "ganti_password", "password akun sendiri")
