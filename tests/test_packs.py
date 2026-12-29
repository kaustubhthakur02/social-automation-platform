import pytest

from app.prompts import PACKS, Brand, build_prompt
from app.results import pack_topics, simple


@pytest.mark.parametrize("industry", sorted(path.name for path in PACKS.iterdir() if path.is_dir()))
def test_every_pack_is_complete(industry):
    prompt = build_prompt(Brand("Test", industry), "Topic", "")
    assert "Industry:" in prompt.instructions and prompt.rules.banned
    topics = pack_topics(industry)
    assert len({simple(topic) for topic in topics}) == len(topics) >= 10
    assert not [t for t in topics for claim in prompt.rules.banned if claim.lower() in t.lower()]
