import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError

from app.core.config import settings
from app.core.database import DbSession
from app.integrations.gowa import verifikasi_signature
from app.webhook import service
from app.webhook.schemas import WebhookEnvelope

log = logging.getLogger(__name__)

# Di bawah /api/: error dijawab JSON (401 tidak dialihkan ke /login). Tanpa session & CSRF:
# keasliannya dijamin HMAC X-Hub-Signature-256.
router = APIRouter(prefix="/api/webhook", tags=["webhook"])


@router.post("/gowa")
async def gowa_webhook(request: Request, db: DbSession):
    body = await request.body()      # HMAC dihitung dari byte mentah, sebelum JSON di-parse
    if not verifikasi_signature(body, request.headers.get("X-Hub-Signature-256"), settings.WHATSAPP_WEBHOOK_SECRET):
        log.warning("webhook_signature_tidak_valid")
        raise HTTPException(status_code=401, detail="Signature tidak valid.")
    try:
        envelope = WebhookEnvelope.model_validate_json(body)
    except ValidationError:
        raise HTTPException(status_code=400, detail="Payload tidak valid.") from None

    pesan = service.pesan_dari_webhook(envelope)
    if pesan is None:
        return {"status": service.Hasil.DIABAIKAN}
    return {"status": await service.terima_pesan(db, pesan)}
