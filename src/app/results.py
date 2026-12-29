"""What a client's posts achieved: by topic, type and posting time, what to post next, and what we learned.

Only counting, no AI. dashboard.py shows it.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.approvals import local_time
from app.insights import Numbers, total
from app.models import (
    Business,
    Decision,
    Platform,
    Post,
    PostStatus,
    PublicationStatus,
)
from app.prompts import PACKS
from app.tracking import newest

YEAR = timedelta(days=365)
STILL_COUNTING = timedelta(days=7)  # a newer post gets more views, so it looks worse than it is
AGAIN_AFTER = timedelta(days=60)  # don't suggest the same topic sooner
MAX_AGAIN, MAX_NEW = 3, 6
MONTHS = 6
PARTS_OF_DAY = [(5, "Night"), (12, "Morning"), (17, "Afternoon"), (21, "Evening"), (24, "Night")]


@dataclass
class Result:
    """One published post. Instagram and Facebook are added up."""

    post: Post
    when: datetime  # on the client's own clock
    platforms: dict[Platform, Numbers]

    @property
    def reach(self) -> int | None:
        return total(n.reach for n in self.platforms.values())

    @property
    def interactions(self) -> int | None:
        return total(n.interactions for n in self.platforms.values())

    @property
    def is_new(self) -> bool:
        return datetime.now(UTC) - self.when < STILL_COUNTING


@dataclass
class Group:
    """Posts with something in common, such as the topic. The numbers are averages for one post."""

    name: str
    results: list[Result] = field(default_factory=list)

    def _average(self, name: str) -> int | None:
        known = [value for result in self.results if (value := getattr(result, name)) is not None]
        return round(sum(known) / len(known)) if known else None

    @property
    def reach(self) -> int | None:
        return self._average("reach")

    @property
    def interactions(self) -> int | None:
        return self._average("interactions")

    @property
    def is_new(self) -> bool:
        return all(result.is_new for result in self.results)

    @property
    def last(self) -> datetime:
        return max(result.when for result in self.results)


def published_at(post: Post) -> datetime | None:
    """When it went online, on the client's clock. A post published by hand has only its planned time."""
    sent = [p.sent_at for p in post.publications if p.status == PublicationStatus.PUBLISHED and p.sent_at]
    return min(sent).astimezone(local_time(post).tzinfo) if sent and post.scheduled_at else local_time(post)


def results_of(db: Session, business: Business, period: timedelta) -> list[Result]:
    """The newest first. Also a post that is online on only one of its platforms."""
    now = datetime.now(UTC)
    query = (
        select(Post)
        .where(
            Post.business_id == business.id,
            Post.scheduled_at.between(now - period, now),
            or_(
                Post.status == PostStatus.PUBLISHED,
                Post.publications.any(status=PublicationStatus.PUBLISHED),
            ),
        )
        .options(selectinload(Post.publications), joinedload(Post.business))
        .order_by(Post.scheduled_at.desc(), Post.id.desc())
    )
    posts = list(db.scalars(query))
    numbers = newest(db, [post.id for post in posts])
    results = []
    for post in posts:
        platforms = {}
        for platform in Platform:
            fetched, typed = (numbers.get((post.id, platform, by_hand)) for by_hand in (False, True))
            if fetched or typed:
                platforms[platform] = (fetched or Numbers()).or_else(typed)
        results.append(Result(post, published_at(post), platforms))
    return results


def simple(text: str) -> str:
    """For comparing topics: "Teeth Whitening!" is "teeth whitening"."""
    return " ".join(re.sub(r"[^\w\s]", " ", text.casefold()).split())


def grouped(results: list[Result], key: Callable[[Result], str], by: str) -> list[Group]:
    """The best first. Groups without the number come last."""
    groups: dict[str, Group] = {}
    for result in results:
        name = key(result)
        groups.setdefault(simple(name) or name, Group(name)).results.append(result)

    def rank(group: Group) -> tuple[int, int]:
        other = "interactions" if by == "reach" else "reach"
        return tuple(-1 if (n := getattr(group, name)) is None else n for name in (by, other))

    return sorted(groups.values(), key=rank, reverse=True)


def by_topic(results: list[Result], by: str) -> list[Group]:
    return grouped(results, lambda r: r.post.topic, by)


def by_type(results: list[Result], by: str) -> list[Group]:
    return grouped(results, lambda r: r.post.type.label, by)


def by_weekday(results: list[Result], by: str) -> list[Group]:
    return grouped(results, lambda r: f"{r.when:%A}", by)


def by_part_of_day(results: list[Result], by: str) -> list[Group]:
    return grouped(results, lambda r: next(name for end, name in PARTS_OF_DAY if r.when.hour < end), by)


def best_measure(results: list[Result]) -> str:
    """People reached says the most, but without Meta's permission we may only know the likes and comments."""
    reach, interactions = (sum(getattr(r, name) is not None for r in results) for name in ("reach", "interactions"))
    return "reach" if reach and reach * 2 >= interactions else "interactions"


@dataclass
class Idea:
    topic: str
    why: str


def pack_topics(industry: str) -> list[str]:
    path = PACKS / industry / "topics.txt"
    return [line for line in path.read_text().splitlines() if line.strip()] if path.is_file() else []


def ideas_for(db: Session, business: Business) -> list[Idea]:
    """The best topics that people haven't seen for a while, then topics of the industry that were never used."""
    results = results_of(db, business, YEAR)
    measure = best_measure(results)
    used = {
        simple(topic): last
        for topic, last in db.execute(
            select(Post.topic, Post.scheduled_at)
            .where(Post.business_id == business.id)
            .order_by(Post.scheduled_at.asc().nulls_last())  # the latest time of each topic wins
        )
    }
    long_ago = datetime.now(UTC) - AGAIN_AFTER

    again = []
    for group in by_topic(results, measure):
        last, number = used.get(simple(group.name)), getattr(group, measure)
        if number and last and last < long_ago:
            did = f"reached {number:,} people" if measure == "reach" else f"got {number:,} likes, comments, shares and saves"
            again.append(Idea(group.name, f"It {did}. Last posted on {group.last:%-d %B}."))

    def is_used(topic: str) -> bool:
        words = f" {simple(topic)} "
        return any(words in f" {old} " or f" {old} " in words for old in used if old)

    new = [Idea(topic, "Not posted yet.") for topic in pack_topics(business.industry) if not is_used(topic)]
    return again[:MAX_AGAIN] + new[:MAX_NEW]


@dataclass
class Month:
    name: str
    posts: int
    first_try: int  # percent approved without changes
    versions: float  # average number of versions until the last answer


def learning(db: Session, business: Business) -> list[Month]:
    """Do we get better at what this client likes? The oldest month first."""
    query = select(Post).where(Post.business_id == business.id, Post.approvals.any()).options(selectinload(Post.approvals))
    months: dict[tuple[int, int], list[Post]] = {}
    for post in db.scalars(query):
        if post.approvals[0].decision and post.scheduled_at:
            when = local_time(post)
            months.setdefault((when.year, when.month), []).append(post)
    rows = []
    for (year, month), posts in sorted(months.items())[-MONTHS:]:
        answered = [sum(1 for a in post.approvals if a.decision) for post in posts]
        good = sum(post.approvals[0].decision == Decision.APPROVED for post in posts)
        rows.append(
            Month(f"{datetime(year, month, 1):%B %Y}", len(posts), round(100 * good / len(posts)), sum(answered) / len(posts))
        )
    return rows
