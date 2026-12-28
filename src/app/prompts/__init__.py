"""Prompt builder: joins the layers (ARCHITECTURE.md, section 12) into what we send to the AI.

Layers 1-4 (base rules, task, industry pack, brand) are the same for every post of a business, so
they go first and OpenAI can cache them. Memory (layer 5) comes with the feedback phase.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from app import checker

PROMPTS = Path(__file__).parent
PACKS = PROMPTS.parent / "packs"
# Plain text, not HTML, so nothing is escaped. A misspelled placeholder is an error.
env = Environment(loader=FileSystemLoader(PROMPTS), undefined=StrictUndefined, autoescape=False)


class PackError(Exception):
    pass


@dataclass(frozen=True)
class Brand:
    """What the AI may know about a business. The approver's number is left out on purpose."""

    name: str
    industry: str
    facts: dict[str, Any] = field(default_factory=dict)
    services: list[str] = field(default_factory=list)
    tone: str = ""
    language: str = "English"
    closing_line: str = ""
    hashtags: list[str] = field(default_factory=list)
    banned_claims: list[str] = field(default_factory=list)
    style_guide: str = ""
    extra_instructions: str = ""


@dataclass(frozen=True)
class Prompt:
    instructions: str  # layers 1-4
    version: str  # changes whenever a template or the pack changes
    rules: checker.Rules


def pack_file(industry: str, name: str) -> str:
    path = PACKS / industry / name
    if not path.is_file():
        raise PackError(f"There is no industry pack for '{industry}' yet. Add src/app/packs/{industry}/{name}")
    return path.read_text(encoding="utf-8").strip()


def build_prompt(brand: Brand, topic: str, notes: str, post_type: str = "carousel") -> Prompt:
    """post_type is a key of checker.LIMITS, and has a template with the same name."""
    limits = checker.LIMITS[post_type]
    pack = pack_file(brand.industry, "rules.txt")
    pack_banned = pack_file(brand.industry, "banned_claims.txt")
    banned = list(dict.fromkeys(brand.banned_claims + pack_banned.splitlines()))
    brand_hashtags = checker.join_hashtags(brand.hashtags, [])
    facts = {"name": brand.name, "services": brand.services, **brand.facts}
    facts_text = json.dumps({k: v for k, v in facts.items() if v}, indent=2, ensure_ascii=False)

    layers = [
        env.get_template("base.txt").render(),
        env.get_template(f"{post_type}.txt").render(
            limits=limits,
            closing_line=brand.closing_line,
            brand_hashtags=brand_hashtags,
            ai_hashtags=checker.HASHTAGS - len(brand_hashtags),
        ),
        pack,
        env.get_template("brand.txt").render(
            facts=facts_text,
            language=brand.language,
            tone=brand.tone,
            closing_line=brand.closing_line,
            style_guide=brand.style_guide,
            extra_instructions=brand.extra_instructions,
            banned=banned,
        ),
    ]
    names = ("base", post_type, "captions", "brand", "post")
    templates = [(PROMPTS / f"{name}.txt").read_text(encoding="utf-8") for name in names]
    version = hashlib.sha256("\0".join([*templates, repr(limits), pack, pack_banned]).encode()).hexdigest()[:10]
    sources = [facts_text, topic, notes, brand.closing_line, brand.style_guide, brand.extra_instructions]
    rules = checker.Rules(
        limits=limits,
        banned=banned,
        language=brand.language,
        closing_line=brand.closing_line,
        brand_hashtags=brand_hashtags,
        sources="\n".join(sources),
    )
    return Prompt("\n\n".join(layer.strip() for layer in layers), version, rules)


def build_request(topic: str, notes: str, last_answer: str = "", problems: list[str] | None = None) -> str:
    """Layer 6: this post, plus what was wrong with the last answer when retrying."""
    template = env.get_template("post.txt")
    return template.render(topic=topic, notes=notes, last_answer=last_answer, problems=problems or []).strip()
