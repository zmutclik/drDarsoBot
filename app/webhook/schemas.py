from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field


class WebhookEnvelope(BaseModel):
    """Amplop webhook GOWA (docs/webhook-payload.md): {event, device_id, session_id?, payload}."""

    model_config = ConfigDict(extra="ignore")

    event: str = Field(max_length=64)
    device_id: str = Field(default="", max_length=100)     # JID perangkat penerima
    session_id: str | None = Field(default=None, max_length=100)   # slot ID perangkat (nilai X-Device-Id)
    payload: dict = Field(default_factory=dict)


class PesanPayload(BaseModel):
    """payload event "message" (hanya field yang dipakai)."""

    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    id: str = Field(min_length=1, max_length=64)
    chat_id: str = Field(default="", max_length=100)
    from_: str = Field(default="", alias="from", max_length=100)
    is_from_me: bool = False
    body: str = ""


@dataclass(frozen=True)
class PesanMasuk:
    """Pesan teks pribadi dari pasien yang lolos filter webhook."""

    device_id: str
    wa_message_id: str
    nomor_wa: str
    jid: str
    pesan: str
