
from fastapi.testclient import TestClient

from app.main import app
from app.webhook import extract_messages

client = TestClient(app)


def test_verify_ok(monkeypatch):
    monkeypatch.setenv("WA_VERIFY_TOKEN", "secret")
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "secret", "hub.challenge": "123"})
    assert r.status_code == 200 and r.text == "123"


def test_verify_wrong_token(monkeypatch):
    monkeypatch.setenv("WA_VERIFY_TOKEN", "secret")
    r = client.get("/webhook", params={"hub.mode": "subscribe", "hub.verify_token": "nope", "hub.challenge": "123"})
    assert r.status_code == 403


def test_button_tap_is_parsed():
    payload = {"entry": [{"changes": [{"value": {"messages": [
        {"from": "919000000000", "id": "wamid.1", "type": "button", "button": {"text": "Approve", "payload": "Approve"}}
    ]}}]}]}
    assert extract_messages(payload)[0]["text"] == "Approve"


def test_post_returns_ok(monkeypatch):
    monkeypatch.delenv("WA_APP_SECRET", raising=False)
    assert client.post("/webhook", json={"entry": []}).json() == {"status": "ok"}
