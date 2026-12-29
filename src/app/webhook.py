"""WhatsApp webhook: Meta's verify check (GET) and incoming messages (POST)."""

import hashlib
import hmac
import logging
import os

from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

load_dotenv()
log = logging.getLogger("whatsapp.webhook")
router = APIRouter()


@router.get("/webhook", response_class=PlainTextResponse)
def verify(
    mode: str = Query("", alias="hub.mode"),
    token: str = Query("", alias="hub.verify_token"),
    challenge: str = Query("", alias="hub.challenge"),
):
    """Meta calls this once when you save the webhook. Echo the challenge if the token matches."""
    expected = os.environ.get("WA_VERIFY_TOKEN", "")
    if mode == "subscribe" and expected and hmac.compare_digest(token, expected):
        return challenge
    raise HTTPException(status_code=403, detail="Verify token does not match")


def _signature_ok(body: bytes, header: str) -> bool:
    """Check Meta's signature when WA_APP_SECRET is set. Skipped if it isn't."""
    secret = os.environ.get("WA_APP_SECRET", "")
    if not secret:
        return True
    digest = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(f"sha256={digest}", header)


def extract_messages(payload: dict) -> list[dict]:
    """Flatten Meta's nested payload into simple dicts: sender, kind, text, button_id."""
    found = []
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for message in change.get("value", {}).get("messages", []):
                kind = message.get("type", "")
                item = {"from": message.get("from", ""), "id": message.get("id", ""), "kind": kind,
                        "text": "", "button_id": ""}
                if kind == "text":
                    item["text"] = message["text"].get("body", "")
                elif kind == "button":  # tap on a template quick-reply button
                    item["text"] = message["button"].get("text", "")
                    item["button_id"] = message["button"].get("payload", "")
                elif kind == "interactive":  # tap on a normal message's button
                    reply = message["interactive"].get("button_reply", {})
                    item["text"] = reply.get("title", "")
                    item["button_id"] = reply.get("id", "")
                found.append(item)
    return found


@router.post("/webhook")
async def receive(request: Request):
    body = await request.body()
    if not _signature_ok(body, request.headers.get("X-Hub-Signature-256", "")):
        raise HTTPException(status_code=403, detail="Bad signature")
    for message in extract_messages(await request.json()):
        log.warning("WhatsApp message: %s", message)  # Phase 6 will act on these
    return {"status": "ok"}  # always answer 200 quickly, or Meta retries
