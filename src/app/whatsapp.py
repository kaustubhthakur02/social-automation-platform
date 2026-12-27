"""Send a WhatsApp message through the Cloud API."""

import os

import httpx
from dotenv import load_dotenv

load_dotenv()

GRAPH = "https://graph.facebook.com/v23.0"


class WhatsAppError(Exception):
    pass


def send_text(to: str, body: str) -> str:
    """Send a plain text message. `to` is the number with country code, digits only."""
    response = httpx.post(
        f"{GRAPH}/{os.environ['WA_PHONE_NUMBER_ID']}/messages",
        headers={"Authorization": f"Bearer {os.environ['WA_ACCESS_TOKEN']}"},
        json={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": body}},
        timeout=30,
    )
    data = response.json()
    if "error" in data:
        raise WhatsAppError(data["error"].get("message", "Unknown WhatsApp error"))
    return data["messages"][0]["id"]


def _one_line(text: str, limit: int = 300) -> str:
    """Template variables cannot hold line breaks, tabs or long runs of spaces."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def send_approval_template(
    to: str, image_url: str, approver: str, business: str, caption: str, scheduled: str, language: str = "en"
) -> str:
    """Send the approved `post_approval_request` template: image header, 4 variables, 2 buttons."""
    values = [_one_line(approver, 60), _one_line(business, 60), _one_line(caption), _one_line(scheduled, 60)]
    response = httpx.post(
        f"{GRAPH}/{os.environ['WA_PHONE_NUMBER_ID']}/messages",
        headers={"Authorization": f"Bearer {os.environ['WA_ACCESS_TOKEN']}"},
        json={
            "messaging_product": "whatsapp",
            "to": to,
            "type": "template",
            "template": {
                "name": "post_approval_request",
                "language": {"code": language},
                "components": [
                    {"type": "header", "parameters": [{"type": "image", "image": {"link": image_url}}]},
                    {"type": "body", "parameters": [{"type": "text", "text": v} for v in values]},
                ],
            },
        },
        timeout=30,
    )
    data = response.json()
    if "error" in data:
        raise WhatsAppError(data["error"].get("message", "Unknown WhatsApp error"))
    return data["messages"][0]["id"]
