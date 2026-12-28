import pytest

from app.prompts import PACKS, Brand, build_prompt


@pytest.mark.parametrize("industry", sorted(path.name for path in PACKS.iterdir() if path.is_dir()))
def test_every_pack_is_complete(industry):
    prompt = build_prompt(Brand("Test", industry), "Topic", "")
    assert "Industry:" in prompt.instructions and prompt.rules.banned
