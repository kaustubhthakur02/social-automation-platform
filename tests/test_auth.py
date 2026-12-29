import re

import pytest

from app import auth
from app.auth import MAX_FAILURES, PUBLIC_PATHS, password_ok
from app.config import settings
from app.main import app

PASSWORD = "correct horse battery"


def test_every_route_is_locked_unless_public(anonymous):
    checked = 0
    for path, methods in app.openapi()["paths"].items():
        if path in PUBLIC_PATHS:
            continue
        for method in methods:
            response = anonymous.request(method, path.replace("{business_id}", "1"))
            assert response.status_code == 401, f"{method} {path} is open"
            checked += 1
    assert checked >= 7
    for path in ("/docs", "/redoc", "/openapi.json", "/does-not-exist", "/login/", "//docs"):
        assert anonymous.get(path).status_code == 401, f"{path} is open"


def test_the_look_is_public_but_nothing_else_in_the_folder_above(anonymous):
    page = anonymous.get("/login").text
    for address in re.findall(r'"(/static/[^"]+)"', page):
        assert anonymous.get(address).status_code == 200, address
    assert page.count("/static/") >= 4
    for path in ("/static/", "/static/../config.py", "/static/%2e%2e/config.py", "/static/..%2fconfig.py"):
        assert anonymous.get(path).status_code in (401, 404), path


def test_health_is_public(anonymous):
    assert anonymous.get("/health").status_code == 200


def test_browser_is_sent_to_the_login_page(anonymous):
    response = anonymous.get("/", headers={"accept": "text/html"})
    assert response.status_code == 303 and response.headers["location"] == "/login"
    assert "Password" in anonymous.get("/login").text


def test_log_in_and_out(anonymous):
    response = anonymous.post("/login", data={"password": PASSWORD})
    assert response.status_code == 303
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    assert anonymous.get("/businesses").status_code == 200
    assert anonymous.get("/docs").status_code == 200

    anonymous.post("/logout")
    assert anonymous.get("/businesses").status_code == 401


def test_wrong_password(anonymous):
    assert anonymous.post("/login", data={"password": "nope"}).status_code == 401
    assert anonymous.get("/businesses").status_code == 401


def test_forged_cookie_is_ignored(anonymous):
    anonymous.cookies.set("session", "eyJhZG1pbiI6IHRydWV9.abc.def")
    assert anonymous.get("/businesses").status_code == 401


def test_too_many_wrong_passwords(anonymous):
    for _ in range(MAX_FAILURES):
        assert anonymous.post("/login", data={"password": "nope"}).status_code == 401
    assert anonymous.post("/login", data={"password": PASSWORD}).status_code == 429


def test_nobody_can_log_in_before_a_password_is_set(anonymous, monkeypatch):
    monkeypatch.setattr(settings, "admin_password_hash", "")
    assert anonymous.post("/login", data={"password": ""}).status_code in (422, 503)
    assert anonymous.post("/login", data={"password": "x"}).status_code == 503


def answer(monkeypatch, *answers):
    replies = iter(answers)
    monkeypatch.setattr(auth.getpass, "getpass", lambda prompt: next(replies))


def test_set_password_keeps_the_rest_of_env(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("IG_USER_ID=123\nSESSION_SECRET=old\nWA_VERIFY_TOKEN='a b'")
    monkeypatch.chdir(tmp_path)
    answer(monkeypatch, PASSWORD, PASSWORD)
    auth.set_password()

    lines = env.read_text().splitlines()
    assert "IG_USER_ID=123" in lines and "WA_VERIFY_TOKEN='a b'" in lines
    values = dict(line.split("=", 1) for line in lines)
    assert values["SESSION_SECRET"] != "old"
    assert password_ok(PASSWORD, values["ADMIN_PASSWORD_HASH"])
    assert PASSWORD not in env.read_text()


@pytest.mark.parametrize("answers", [("short",), (PASSWORD, "something different")])
def test_bad_new_password_changes_nothing(tmp_path, monkeypatch, answers):
    env = tmp_path / ".env"
    env.write_text("IG_USER_ID=123\n")
    monkeypatch.chdir(tmp_path)
    answer(monkeypatch, *answers)
    with pytest.raises(SystemExit):
        auth.set_password()
    assert env.read_text() == "IG_USER_ID=123\n"
