"""The pages to add and edit a client, and the home page."""

import pytest
from sqlalchemy import func, select
from test_dashboard import add_post

from app.clients import Wrong, read_phone, read_times
from app.models import Business, PostStatus
from app.posts import STAGES

FORM = {"name": "Smile Dental", "industry": "dental", "language": "English", "timezone": "Asia/Kolkata"}
FULL = FORM | {
    "services": "Braces\r\n\r\n Teeth   whitening \r\nBraces",
    "phone": "098765 43210",
    "address": "Main Road",
    "other_facts": "Parking: free, behind the building\r\nCurrent offer: 10% off: today",
    "tone": "warm",
    "hashtags": "Smile, #Pune  #Smile",
    "banned_claims": "cheapest\r\nbest in town",
    "posting_times": "6:30 pm, 10:00",
    "approver_number": "+91 98765-43210",
    "monthly_ai_limit_usd": "7.5",
}


def add(client, db, **changes):
    response = client.post("/clients/new", data=FULL | changes)
    assert response.status_code == 303, response.text
    return db.scalar(select(Business).order_by(Business.id.desc()))


def test_add_a_client(client, db):
    business = add(client, db)
    profile = business.brand_profile
    assert (business.name, business.industry, str(business.monthly_ai_limit_usd)) == ("Smile Dental", "dental", "7.50")
    assert profile.services == ["Braces", "Teeth whitening"]
    assert profile.facts == {
        "phone": "098765 43210", "address": "Main Road",
        "parking": "free, behind the building", "current_offer": "10% off: today",
    }  # fmt: skip
    assert profile.hashtags == ["#Smile", "#Pune"] and profile.banned_claims == ["cheapest", "best in town"]
    assert profile.posting_times == ["10:00", "18:30"] and profile.approver_number == "919876543210"
    page = client.get("/clients").text
    assert "Smile Dental" in page and f'id="client-{business.id}"' in page and "Still to set up" in page
    assert 'data-times="10:00,18:30"' in client.get("/posts/new").text


def test_only_the_name_and_industry_are_needed(client, db):
    assert client.get("/clients/new").status_code == 200
    assert client.post("/clients/new", data=FORM).status_code == 303
    assert db.scalar(select(Business)).brand_profile.approver_number is None


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("name", " ", "Enter a name"),
        ("industry", "salon", "Choose an industry"),
        ("language", "", "Enter a language"),
        ("timezone", "India", "Choose a timezone"),
        ("phone", "98765 4321", "this one has 9"),
        ("approver_number", "call me", "only digits"),
        ("posting_times", "10:00, evening", "is not a time"),
        ("monthly_ai_limit_usd", "-1", "Enter an amount"),
        ("monthly_ai_limit_usd", "many", "Enter an amount"),
        ("other_facts", "free parking", "on its own line"),
        ("other_facts", "Phone: 1", "its own box"),
        ("tone", "x" * 2001, "at most 2000"),
    ],
)
def test_mistakes_are_explained_and_nothing_is_lost(client, db, field, value, message):
    response = client.post("/clients/new", data=FULL | {field: value})
    assert response.status_code == 422 and message in response.text and "Main Road" in response.text
    assert db.scalar(select(func.count(Business.id))) == 0


def test_a_name_is_used_once(client, db):
    business = add(client, db)
    assert "already have a client" in client.post("/clients/new", data=FULL | {"name": "SMILE dental"}).text
    assert client.post(f"/clients/{business.id}/edit", data=FULL | {"tone": "calm"}).status_code == 303


def test_saving_without_changes_changes_nothing(client, db):
    business = add(client, db)
    profile = business.brand_profile
    profile.facts = profile.facts | {"offers": ["Free check-up", "Scaling"], "empty": [], "phone": "98765 4321", "openOn": "Sunday\nMonday", "floors": 2}
    profile.logo, profile.colours, business.drive_folder_id = "/media/x.png", {"primary": "#112233"}, "folder"
    db.commit()
    before = client.get(f"/businesses/{business.id}").json()
    page = client.get(f"/clients/{business.id}/edit").text
    assert "offers: Free check-up; Scaling" in page

    from app.clients import form_of

    response = client.post(f"/clients/{business.id}/edit", data=form_of(business))
    assert response.status_code == 303, response.text
    after = client.get(f"/businesses/{business.id}").json()
    for data in (before, after):
        del data["updated_at"], data["brand_profile"]["updated_at"]
    assert after == before


def test_edit(client, db):
    business = add(client, db)
    changes = {"name": "New name", "other_facts": "", "approver_number": "", "services": "Implants"}
    client.post(f"/clients/{business.id}/edit", data=FULL | changes)
    db.refresh(business)
    db.refresh(business.brand_profile)
    assert business.name == "New name" and business.brand_profile.services == ["Implants"]
    assert set(business.brand_profile.facts) == {"phone", "address"} and business.brand_profile.approver_number is None
    assert client.get("/clients/999999/edit").status_code == 404


def test_phone_numbers():
    india = "Asia/Kolkata"
    for text in ("9876543210", "098765 43210", "+91 98765 43210", "0091-9876543210", "919876543210"):
        assert read_phone(text, india) == "919876543210", text
    assert read_phone("9123456789", india) == "919123456789"  # a local number that starts with 91
    assert read_phone("+49 170 1234567", india) == "491701234567"
    for text in ("987654321", "98765432101", "+91 98765 4321", "abc", "+", "९८७६५४३२१०"):
        with pytest.raises(Wrong):
            read_phone(text, india)


def test_times():
    assert read_times("") == [] and read_times("9 am, 18.30; 6:30PM\n9:00") == ["09:00", "18:30"]
    with pytest.raises(Wrong):
        read_times("25:00")


def test_home(client, db, business):
    assert "Nothing needs you right now." in client.get("/").text
    add_post(db, business, "<b>Soon</b>", days_ago=-2, status=PostStatus.PREPARED)
    add_post(db, business, "Done", days_ago=3, reach=1234)
    page = client.get("/").text
    assert "1 post needs you." in page and "&lt;b&gt;Soon" in page and "<b>Soon</b>" not in page and "1,234" in page
    assert "to set up" in page and "Approve and publish" in client.get("/publish").text


def test_home_without_clients(client):
    assert "add your first client" in client.get("/").text.replace("&#39;", "'")


def test_stages(client, db, business):
    """Every status is at one stage, and the numbers on Home lead to exactly those posts."""
    listed = [status for _, statuses in STAGES.values() for status in statuses]
    assert sorted(listed) == sorted(set(PostStatus) - {PostStatus.SKIPPED})
    add_post(db, business, "Whitening", days_ago=-2, status=PostStatus.PREPARED)
    add_post(db, business, "Braces", days_ago=-3, status=PostStatus.AWAITING_APPROVAL)
    add_post(db, business, "Implants", days_ago=-3, status=PostStatus.SKIPPED)
    home = client.get("/").text
    assert 'href="/posts?show=check"' in home and "Next up is" in home
    page = client.get(f"/posts?show=client&business_id={business.id}").text
    assert "Braces" in page and "Whitening" not in page and 'name="show" value="client"' in page
    assert "No posts here now" in client.get("/posts?show=published").text
    everything = client.get("/posts?show=<b>").text
    assert "All posts" in everything and all(topic in everything for topic in ("Whitening", "Braces", "Implants"))
