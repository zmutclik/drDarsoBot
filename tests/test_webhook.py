import base64
import hashlib
import hmac
import json

import httpx
import pytest
from sqlalchemy import func, select

from app.core.config import settings
from app.core.database import async_session_factory
from app.integrations.gowa import GowaError
from app.jobs.models import Job
from app.webhook.models import Percakapan
from app.bot.models import MessageLog
from app.bot.service import Jawaban, hash_nomor, pesan_cadangan
from app.webhook.service import TASK_BALAS
from app.webhook.tasks import balas_pesan

SECRET = "rahasia-webhook-test"
URL = "/api/webhook/gowa"
DEVICE_JID = "6281100000001@s.whatsapp.net"


@pytest.fixture(autouse=True)
def webhook_settings(monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(settings, "GOWA_BASE_URL", "http://gowa.test")
    monkeypatch.setattr(settings, "GOWA_BASIC_AUTH", "bot:pw")
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MENIT", 10)
    monkeypatch.setattr(settings, "BLOCKED_NUMBERS", "")
    monkeypatch.setattr(settings, "LLM_API_KEY", "")         # alur LLM diuji di test_bot.py; di sini → cadangan


def pesan(msg_id="3EB0AAA1", body="Jadwal poli anak?", dari="6285712342231@s.whatsapp.net", **extra) -> dict:
    payload = {"id": msg_id, "chat_id": dari, "from": dari, "is_from_me": False, "body": body, **extra}
    return {"event": "message", "device_id": DEVICE_JID, "session_id": "info", "payload": payload}


async def kirim(client, data, secret=SECRET, signature=None):
    body = json.dumps(data).encode()
    sig = signature or "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return await client.post(URL, content=body, headers={"X-Hub-Signature-256": sig,
                                                          "Content-Type": "application/json"})


async def semua_percakapan() -> list[Percakapan]:
    async with async_session_factory() as db:
        return list(await db.scalars(select(Percakapan).order_by(Percakapan.id)))


async def jumlah_job() -> int:
    async with async_session_factory() as db:
        return await db.scalar(select(func.count()).select_from(Job))


# ---------- Signature ----------

@pytest.mark.parametrize("signature", [None, "sha256=00", "md5=abc"])
async def test_signature_salah_ditolak_401_json(client, signature):
    if signature is None:
        resp = await client.post(URL, content=json.dumps(pesan()).encode())
    else:
        resp = await kirim(client, pesan(), signature=signature)
    assert resp.status_code == 401
    assert resp.headers["content-type"].startswith("application/json")   # bukan redirect ke /login
    assert await semua_percakapan() == []


async def test_secret_kosong_menolak_semua(client, monkeypatch):
    monkeypatch.setattr(settings, "WHATSAPP_WEBHOOK_SECRET", "")
    resp = await kirim(client, pesan(), secret="")
    assert resp.status_code == 401


async def test_signature_dihitung_dari_body_mentah(client):
    # Body yang diubah setelah ditandatangani (mis. spasi) harus ditolak
    body = json.dumps(pesan()).encode()
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    resp = await client.post(URL, content=body + b" ", headers={"X-Hub-Signature-256": sig})
    assert resp.status_code == 401


async def test_json_tidak_valid_400(client):
    body = b"bukan json"
    sig = "sha256=" + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest()
    resp = await client.post(URL, content=body, headers={"X-Hub-Signature-256": sig})
    assert resp.status_code == 400


# ---------- Penyimpanan & filter ----------

async def test_pesan_teks_disimpan_dan_job_balasan_dibuat(client):
    resp = await kirim(client, pesan())
    assert resp.status_code == 200 and resp.json() == {"status": "disimpan"}
    [row] = await semua_percakapan()
    assert (row.device_id, row.nomor_wa, row.jid, row.arah, row.pengirim, row.wa_message_id) == (
        "info", "6285712342231", "6285712342231@s.whatsapp.net", "masuk", "pasien", "3EB0AAA1")
    async with async_session_factory() as db:
        job = await db.scalar(select(Job))
    assert job.task == TASK_BALAS and job.payload == {"percakapan_id": row.id}


async def test_device_id_jid_dipakai_bila_session_id_kosong(client):
    data = pesan()
    data.pop("session_id")
    await kirim(client, data)
    [row] = await semua_percakapan()
    assert row.device_id == DEVICE_JID


async def test_pesan_duplikat_diabaikan(client):
    assert (await kirim(client, pesan())).json()["status"] == "disimpan"
    assert (await kirim(client, pesan())).json()["status"] == "duplikat"
    assert len(await semua_percakapan()) == 1 and await jumlah_job() == 1


async def test_id_sama_dari_perangkat_lain_bukan_duplikat(client):
    await kirim(client, pesan())
    lain = pesan()
    lain["session_id"] = "igd"
    assert (await kirim(client, lain)).json()["status"] == "disimpan"


@pytest.mark.parametrize("data", [
    pesan(is_from_me=True),
    pesan(dari="120363000000@g.us"),
    pesan(chat_id="120363000000@g.us"),
    pesan(dari="status@broadcast"),
    pesan(body="   "),
    {"event": "message.ack", "device_id": DEVICE_JID, "payload": {"ids": ["x"]}},
    {"event": "message", "device_id": DEVICE_JID, "payload": {"body": "tanpa id"}},
])
async def test_pesan_yang_tidak_dilayani_diabaikan(client, data):
    resp = await kirim(client, data)
    assert resp.status_code == 200 and resp.json() == {"status": "diabaikan"}
    assert await semua_percakapan() == [] and await jumlah_job() == 0


async def test_pesan_panjang_dipotong(client):
    await kirim(client, pesan(body="a" * 10_000))
    [row] = await semua_percakapan()
    assert len(row.pesan) == 4000


async def test_nomor_diblokir(client, monkeypatch):
    monkeypatch.setattr(settings, "BLOCKED_NUMBERS", "6281999, +6285712342231")
    assert (await kirim(client, pesan())).json()["status"] == "diblokir"
    assert await semua_percakapan() == []


async def test_rate_limit_per_nomor(client, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_PER_MENIT", 2)
    hasil = [(await kirim(client, pesan(msg_id=f"M{i}"))).json()["status"] for i in range(3)]
    assert hasil == ["disimpan", "disimpan", "rate_limit"]
    # Nomor lain tidak terdampak
    assert (await kirim(client, pesan(msg_id="L1", dari="628222@s.whatsapp.net"))).json()["status"] == "disimpan"


# ---------- Job balasan ----------

def gowa_mock(status=200, calls=None, status_mengetik=200):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(request)
        if request.url.path == "/send/chat-presence":
            return httpx.Response(status_mengetik, json={"code": "SUCCESS"})
        return httpx.Response(status, json={"code": "SUCCESS", "message": "Success",
                                            "results": {"message_id": "3EBOUT1", "status": "sent"}})
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_balasan_dikirim_lewat_perangkat_penerima_dan_dicatat(client):
    await kirim(client, pesan())
    [masuk] = await semua_percakapan()
    calls: list[httpx.Request] = []
    async with gowa_mock(calls=calls) as http:
        await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=masuk.id)
        await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=masuk.id)  # retry

    # Indikator mengetik dulu, lalu pesan; retry tidak mengirim ulang (idempotent)
    assert [c.url.path for c in calls] == ["/send/chat-presence", "/send/message"]
    assert json.loads(calls[0].content) == {"phone": "6285712342231@s.whatsapp.net", "action": "start"}
    assert calls[0].headers["X-Device-Id"] == "info"
    req = calls[1]
    assert str(req.url) == "http://gowa.test/send/message"
    assert req.headers["X-Device-Id"] == "info"
    assert req.headers["Authorization"] == "Basic " + base64.b64encode(b"bot:pw").decode()
    assert json.loads(req.content) == {"phone": "6285712342231@s.whatsapp.net", "message": pesan_cadangan()}

    _, keluar = await semua_percakapan()
    assert (keluar.arah, keluar.pengirim, keluar.balasan_untuk_id, keluar.wa_message_id, keluar.device_id) == (
        "keluar", "bot", masuk.id, "3EBOUT1", "info")
    async with async_session_factory() as db:
        [log] = list(await db.scalars(select(MessageLog)))
    assert (log.percakapan_id, log.device_id, log.status, log.sumber_error, log.pesan) == (
        keluar.id, "info", "error", "llm", masuk.pesan)
    assert log.nomor_wa_hash == hash_nomor("6285712342231") and "6285712342231" not in log.nomor_wa_hash


async def test_gowa_gagal_job_error_tanpa_catatan_keluar(client):
    await kirim(client, pesan())
    [masuk] = await semua_percakapan()
    calls: list[httpx.Request] = []
    async with gowa_mock(status=500, calls=calls) as http:
        with pytest.raises(GowaError):                         # worker yang me-retry dengan backoff
            await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=masuk.id)
    assert len(await semua_percakapan()) == 1
    # Gagal kirim: indikator mengetik dihentikan (pesan yang terkirim menghapusnya sendiri, ini tidak)
    assert json.loads(calls[-1].content)["action"] == "stop"


async def test_indikator_mengetik_gagal_tidak_menghalangi_balasan(client):
    await kirim(client, pesan())
    [masuk] = await semua_percakapan()
    async with gowa_mock(status_mengetik=500) as http:
        await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=masuk.id)
    assert len(await semua_percakapan()) == 2


async def test_indikator_mengetik_diperbarui_selama_menunggu_llm(client, monkeypatch):
    import asyncio

    from app.webhook import tasks

    async def jawab_lambat(http, pesan, riwayat):
        await asyncio.sleep(0.05)
        return Jawaban(teks="ok")

    monkeypatch.setattr(tasks, "INTERVAL_MENGETIK", 0.01)
    monkeypatch.setattr(tasks.bot, "jawab", jawab_lambat)
    await kirim(client, pesan())
    [masuk] = await semua_percakapan()
    calls: list[httpx.Request] = []
    async with gowa_mock(calls=calls) as http:
        await balas_pesan({"db": async_session_factory, "http": http}, percakapan_id=masuk.id)
    jalur = [c.url.path for c in calls]
    assert jalur[-1] == "/send/message" and jalur.count("/send/chat-presence") >= 3
