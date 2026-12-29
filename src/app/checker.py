"""Checks the AI's answer in code before anyone sees it. Each problem is written so the AI can fix it."""

import re
import unicodedata
from dataclasses import dataclass, field, replace

from pydantic import BaseModel, ConfigDict, Field, field_validator


@dataclass(frozen=True)
class Limits:
    """Used by both the prompt and the checks, so they can't disagree."""

    slides: int = 5  # a single image is a post with one slide
    headline_words: int = 8
    body_words: int = 25
    instagram_words: tuple[int, int] = (40, 120)
    facebook_words: tuple[int, int] = (50, 150)
    caption_characters: int = 2200  # Instagram's limit


# By PostType value. Only these types can be written by the AI
LIMITS = {
    "carousel": Limits(),
    "single": Limits(slides=1, body_words=20),
    "reel": Limits(headline_words=7, body_words=14),  # its slides are the scenes: read in a few seconds
}
# By Measure value: the field a client's word limit changes, and the lowest limit that still makes sense
MEASURED = {
    "slide_headline": ("headline_words", 3),
    "slide_text": ("body_words", 8),
    "instagram_caption": ("instagram_words", 20),
    "facebook_caption": ("facebook_words", 20),
}
HASHTAGS = 5  # in total, including the business's own
CAPTION_SLACK = 0.2  # a caption a few words too long isn't worth paying for another try


def tighten(limits: Limits, word_limits: dict[str, int]) -> Limits:
    """With this client's own word limits. They can only make a text shorter: the slides have no room for more."""
    changes = {}
    for measure, words in word_limits.items():
        name, lowest = MEASURED[measure]
        now, words = getattr(limits, name), max(words, lowest)
        if isinstance(now, int):
            changes[name] = min(now, words)
        elif words < now[1]:
            changes[name] = (min(now[0], words // 2), words)
    return replace(limits, **changes)


class Slide(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headline: str = Field(description="Short headline")
    body: str = Field(description="Supporting text")

    @field_validator("headline", "body")
    @classmethod
    def one_line(cls, value: str) -> str:
        return " ".join(value.split())


class PostText(BaseModel):
    """The shape of the AI's answer. OpenAI's strict mode needs every field required and no extras."""

    model_config = ConfigDict(extra="forbid")

    slides: list[Slide] = Field(description="The slides, in order")
    instagram_caption: str
    facebook_caption: str
    hashtags: list[str]


@dataclass(frozen=True)
class Rules:
    """What one business's posts are checked against."""

    limits: Limits = LIMITS["carousel"]
    banned: list[str] = field(default_factory=list)
    language: str = "English"
    closing_line: str = ""
    brand_hashtags: list[str] = field(default_factory=list)
    sources: str = ""  # every fact we gave the AI


def join_hashtags(brand: list[str], topic: list[str]) -> list[str]:
    """The business's hashtags first, no repeats, at most HASHTAGS."""
    unique = {}
    for tag in brand + topic:
        tag = "#" + tag.strip().lstrip("#")
        if len(tag) > 1:
            unique.setdefault(tag.lower(), tag)
    return list(unique.values())[:HASHTAGS]


def full_caption(caption: str, post_text: PostText, rules: Rules) -> str:
    """The caption as it will be published."""
    return f"{caption.strip()}\n\n{' '.join(join_hashtags(rules.brand_hashtags, post_text.hashtags))}"


def split_caption(text: str) -> tuple[str, list[str]]:
    """The opposite of full_caption: the caption, and the hashtags of its last paragraph."""
    caption, _, last = text.rpartition("\n\n")
    tags = last.split()
    return (caption, tags) if caption and all(tag.startswith("#") for tag in tags) else (text, [])


def simplify(text: str) -> str:
    """Same text for curly and straight quotes, any dash, and any spacing."""
    text = unicodedata.normalize("NFKC", text).replace("’", "'").replace("‘", "'")
    return " ".join(re.sub(r"[-‐‑‒–—]", " ", text).lower().split())


def has_phrase(text: str, phrase: str) -> bool:
    phrase = simplify(phrase)
    return bool(phrase) and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", simplify(text)) is not None


def tag_has_phrase(tag: str, phrase: str) -> bool:
    """#PainFreeDentist and #painfreedentist both contain "pain-free"."""
    words = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", tag.lstrip("#")).replace("_", " ")
    joined = simplify(phrase).replace(" ", "")
    # Short words appear inside innocent ones ("cure" in "manicure"), so those need a word of their own
    return has_phrase(words, phrase) or (len(joined) >= 7 and joined in tag.lower().replace("_", ""))


PRICE = re.compile(r"(?:₹|\brs\.?|\binr|\$|€|£)\s*(\d[\d,]*(?:\.\d+)?)|(\d[\d,]*(?:\.\d+)?)\s*(?:rupees|/-)", re.IGNORECASE)
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent\b|per cent\b)", re.IGNORECASE)
PHONE = re.compile(r"\+?\d[\d\s()-]{6,}\d")
LINK = re.compile(r"https?://\S+|\bwww\.\S+|\b[\w-]+\.(?:com|in|org|net|co)\b|\S+@\S+\.\w+")


def invented_details(text: str, sources: str) -> list[str]:
    """Prices, percentages, phone numbers and links that aren't in the facts we gave."""
    numbers = {n.replace(",", "") for n in re.findall(r"\d[\d,]*(?:\.\d+)?", sources)}
    source_digits = re.sub(r"[\s()+-]", "", sources)
    found = []
    for pattern in (PRICE, PERCENT):
        for match in pattern.finditer(text):
            number = next(filter(None, match.groups())).rstrip(",").replace(",", "")
            if number not in numbers:
                found.append(match.group().strip())
    for match in PHONE.finditer(text):
        digits = re.sub(r"\D", "", match.group())
        if len(digits) >= 8 and digits not in source_digits:
            found.append(match.group().strip())
    for match in LINK.finditer(text):
        if match.group().rstrip(".,!?)").lower() not in sources.lower():
            found.append(match.group())
    return list(dict.fromkeys(found))


def other_script(text: str) -> bool:
    return any(c.isalpha() and not unicodedata.name(c, "").startswith(("LATIN", "FEMININE", "MASCULINE")) for c in text)


def check(post_text: PostText, rules: Rules) -> list[str]:
    """Return the problems. An empty list means the text can be used."""
    problems = []
    limits = rules.limits

    if len(post_text.slides) != limits.slides:
        problems.append(f"The number of slides is {len(post_text.slides)}; it must be exactly {limits.slides}.")
    for number, slide in enumerate(post_text.slides, start=1):
        for name, text, limit in (
            ("headline", slide.headline, limits.headline_words),
            ("body", slide.body, limits.body_words),
        ):
            words = len(text.split())
            if not words:
                problems.append(f"Slide {number} {name} is empty.")
            elif words > limit:
                problems.append(f"Slide {number} {name} has {words} words; the limit is {limit}.")
        if any(unicodedata.category(c) == "So" for c in slide.headline + slide.body):
            problems.append(f"Slide {number} has an emoji. Remove it.")

    for name, caption, (low, high) in (
        ("Instagram caption", post_text.instagram_caption, limits.instagram_words),
        ("Facebook caption", post_text.facebook_caption, limits.facebook_words),
    ):
        words = len(caption.split())
        if not low * (1 - CAPTION_SLACK) <= words <= high * (1 + CAPTION_SLACK):
            problems.append(f"{name} has {words} words; it needs {low} to {high}.")
        if len(full_caption(caption, post_text, rules)) > limits.caption_characters:
            problems.append(f"{name} is too long; the limit is {limits.caption_characters} characters.")
        if re.search(r"#\w", caption):
            problems.append(f"{name} has a hashtag inside it. Move it to the hashtags list.")
        if rules.closing_line and simplify(rules.closing_line).rstrip(".!") not in simplify(caption):
            problems.append(f'{name} must end with the closing line: "{rules.closing_line}"')

    for tag in post_text.hashtags:
        if not re.fullmatch(r"#[^\s#.,!?&'-]+", tag):
            problems.append(f"Hashtag '{tag}' must be # followed by one word, with no spaces or punctuation.")
    total = len(join_hashtags(rules.brand_hashtags, post_text.hashtags))
    if total < HASHTAGS:
        problems.append(f"Add {HASHTAGS - total} more different hashtags.")

    text = "\n".join(
        [part for slide in post_text.slides for part in (slide.headline, slide.body)]
        + [post_text.instagram_caption, post_text.facebook_caption]
    )
    for phrase in rules.banned:
        if has_phrase(text, phrase) or any(tag_has_phrase(tag, phrase) for tag in post_text.hashtags):
            problems.append(f"Uses the banned phrase '{phrase}'. Remove it.")
    for detail in invented_details(text, rules.sources):
        problems.append(f"'{detail}' is not in the given facts. Remove it.")
    if rules.language.lower() == "english" and other_script(text):
        problems.append("Some text is not in English. Write everything in English.")
    return problems
