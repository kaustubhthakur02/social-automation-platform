import pytest

DENTIST = {
    "name": "Test Dental",
    "industry": "dental",
    "monthly_ai_limit_usd": "10.50",
    "brand_profile": {
        "tone": "warm",
        "colours": {"primary": "#0E6BA8"},
        "banned_claims": ["painless"],
        "posting_times": ["10:00", "18:30"],
        "approver_number": "919000000000",
    },
}


def create(client, **changes):
    response = client.post("/businesses", json=DENTIST | changes)
    assert response.status_code == 201, response.text
    return response.json()


def test_create_then_read(client):
    created = create(client)
    assert created["timezone"] == "Asia/Kolkata"
    assert created["approval_mode"] == "web"
    assert created["brand_profile"]["posting_times"] == ["10:00", "18:30"]
    assert client.get(f"/businesses/{created['id']}").json() == created


def test_brand_profile_is_always_created(client):
    response = client.post("/businesses", json={"name": "Salon", "industry": "salon"})
    assert response.json()["brand_profile"]["language"] == "English"


def test_list(client):
    first, second = create(client), create(client, name="Second")
    assert [b["id"] for b in client.get("/businesses").json()] == [first["id"], second["id"]]
    assert [b["id"] for b in client.get("/businesses?limit=1&offset=1").json()] == [second["id"]]


def test_update_changes_only_sent_fields(client):
    created = create(client)
    updated = client.patch(f"/businesses/{created['id']}", json={"name": "New name"}).json()
    assert updated["name"] == "New name"
    assert updated["monthly_ai_limit_usd"] == "10.50"
    assert updated["brand_profile"] == created["brand_profile"]


def test_update_brand_profile(client):
    url = f"/businesses/{create(client)['id']}"
    response = client.patch(f"{url}/brand-profile", json={"posting_times": ["09:15"], "approver_number": None})
    assert response.status_code == 200
    profile = client.get(url).json()["brand_profile"]
    assert profile["posting_times"] == ["09:15"]
    assert profile["approver_number"] is None
    assert profile["tone"] == "warm"


@pytest.mark.parametrize(
    "bad",
    [
        {"name": "  "},
        {"timezone": "Asia/Pune"},
        {"approval_mode": "none"},
        {"nmae": "typo"},
        {"name": None},
    ],
)
def test_bad_business_is_rejected(client, bad):
    assert client.post("/businesses", json=DENTIST | bad).status_code == 422
    assert client.patch(f"/businesses/{create(client)['id']}", json=bad).status_code == 422


@pytest.mark.parametrize(
    "bad",
    [
        {"posting_times": ["25:00"]},
        {"posting_times": ["9:00"]},
        {"colours": {"primary": "blue"}},
        {"approver_number": "+91 90000 00000"},
        {"tone": None},
    ],
)
def test_bad_brand_profile_is_rejected(client, bad):
    assert client.post("/businesses", json=DENTIST | {"brand_profile": bad}).status_code == 422
    url = f"/businesses/{create(client)['id']}/brand-profile"
    assert client.patch(url, json=bad).status_code == 422


def test_missing_business_is_404(client):
    assert client.get("/businesses/999999").status_code == 404
    assert client.patch("/businesses/999999", json={"name": "X"}).status_code == 404
    assert client.patch("/businesses/999999/brand-profile", json={"tone": "X"}).status_code == 404
