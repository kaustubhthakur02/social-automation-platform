"""The background worker and its timetable (Celery and Celery Beat). What the jobs do is in jobs.py.

uv run celery -A app.worker worker --beat --pool solo --loglevel INFO --schedule /tmp/social-beat

One worker, one job at a time ("solo"): it needs little memory, and two jobs never work on the same post.
Run only one: a second --beat would start every job twice.
"""

from celery import Celery
from celery.schedules import crontab

from app import jobs, publishing, tracking
from app.config import settings
from app.database import SessionLocal

MINUTE = 60

app = Celery("social", broker=settings.redis_url)
app.conf.update(
    task_ignore_result=True,  # results are in the database, on the post
    broker_connection_retry_on_startup=True,
    # "expires": while the worker is busy or off, old runs are dropped instead of piling up
    beat_schedule={
        "sync-photos": {
            "task": "sync_photos",
            "schedule": crontab(minute="*/10"),
            "options": {"expires": 9 * MINUTE},
        },
        # Hourly, not weekly: it makes what is due, so urgent, late and missed posts are found too
        "prepare-due": {
            "task": "prepare_due",
            "schedule": crontab(minute="5"),
            "options": {"expires": 55 * MINUTE},
        },
        "follow-answers": {
            "task": "follow_answers",
            "schedule": crontab(minute="3-59/10"),
            "options": {"expires": 9 * MINUTE},
        },
        "publish-due": {
            "task": "publish_due",
            "schedule": crontab(minute="*/5"),
            "options": {"expires": 4 * MINUTE},
        },
        # Once a day is enough; the later runs only do what failed or was missed
        "fetch-numbers": {
            "task": "fetch_numbers",
            "schedule": crontab(minute="35", hour="2,8,14,20"),
            "options": {"expires": 60 * MINUTE},
        },
    },
)


@app.task(name="sync_photos")
def sync_photos() -> None:
    with SessionLocal() as db:
        jobs.sync_photos(db)


@app.task(name="prepare_due")
def prepare_due() -> None:
    with SessionLocal() as db:
        post_ids = jobs.posts_to_prepare(db)
    for post_id in post_ids:
        prepare_post.apply_async((post_id,), expires=55 * MINUTE)


@app.task(name="prepare_post")
def prepare_post(post_id: int) -> None:
    with SessionLocal() as db:
        jobs.prepare_post(db, post_id)


@app.task(name="follow_answers")
def follow_answers() -> None:
    with SessionLocal() as db:
        jobs.skip_unanswered(db)
        jobs.read_answers(db)
        post_ids = jobs.posts_to_remake(db)
    for post_id in post_ids:
        remake_post.apply_async((post_id,), expires=9 * MINUTE)


@app.task(name="remake_post")
def remake_post(post_id: int) -> None:
    with SessionLocal() as db:
        jobs.remake_post(db, post_id)


@app.task(name="publish_due")
def publish_due() -> None:
    with SessionLocal() as db:
        jobs.finalize_approved(db)  # first, for a post approved just before its posting time
        publishing.publish_due(db)


@app.task(name="fetch_numbers")
def fetch_numbers() -> None:
    with SessionLocal() as db:
        tracking.fetch_numbers(db)
