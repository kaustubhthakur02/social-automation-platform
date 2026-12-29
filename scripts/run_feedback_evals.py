"""Score how well the AI understands clients' comments. Run after changing prompts/feedback.txt or the model.

    uv run python scripts/run_feedback_evals.py    # a few seconds; costs real money, about one rupee

Add a comment to evals/feedback.json when the AI misunderstood one. The database isn't used.
"""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from pathlib import Path

from app.ai import AiError
from app.feedback import changes_from, read_comment, request_text

EVALS = Path(__file__).parent.parent / "evals"
AT_ONCE = 10


def score(data: dict, sample: dict) -> tuple[list[str], Decimal]:
    """The problems and the cost. Only what the sample names under "expect" is checked."""
    post, approved, expect = data["post"], sample["approved"], sample["expect"]
    slides = [f"{slide['headline']}\n{slide['body']}" for slide in post["slides"]]
    captions = {"Instagram caption": post["instagram_caption"], "Facebook caption": post["facebook_caption"]}
    lessons = {int(id): text for id, text in sample["lessons"].items()}
    try:
        reading, answer = read_comment(
            request_text(data["topic"], approved, sample["comment"], slides, captions, lessons, sample.get("reel", False))
        )
    except AiError as error:
        return [str(error)], Decimal(0)
    if reading is None:
        return ["No usable answer"], answer.usage.cost_usd

    changes = changes_from(reading, approved, len(slides))
    got = {
        **changes,
        "for_person": bool(changes["for_person"]),
        "lessons": len(reading.lessons),
        "category": reading.lessons[0].category if reading.lessons else None,
        "measure": reading.lessons[0].measure if reading.lessons else None,
        "max_words": reading.lessons[0].max_words if reading.lessons else None,
        "replaces": [id for lesson in reading.lessons for id in lesson.replaces],
    }
    if expect.get("measure") == "any_caption":  # one lesson for each caption is right too
        got["lessons"] = min(got["lessons"], 1)
        got["measure"] = "any_caption" if str(got["measure"]).endswith("_caption") else got["measure"]
    problems = [f"{name} is {got[name]}, not {value}" for name, value in expect.items() if got[name] != value]
    return problems + ([f"The answer: {reading.model_dump_json()}"] if problems else []), answer.usage.cost_usd


def main() -> int:
    data = json.loads((EVALS / "feedback.json").read_text(encoding="utf-8"))
    with ThreadPoolExecutor(AT_ONCE) as pool:
        results = list(pool.map(lambda sample: score(data, sample), data["comments"]))
    for sample, (problems, _) in zip(data["comments"], results, strict=True):
        print(f"{'FAIL' if problems else 'pass'}  {sample['comment'][:70]!r}")
        for problem in problems:
            print(f"    - {problem}")
    passed = sum(not problems for problems, _ in results)
    print(f"\npassed {passed}/{len(results)}, cost ${sum(cost for _, cost in results):.4f}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
