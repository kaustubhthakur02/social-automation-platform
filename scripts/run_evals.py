"""Score the AI writing on sample topics. Run after every change to a prompt, pack, check or model.

    uv run python scripts/run_evals.py                      # under a minute; costs real money, a few rupees
    uv run python scripts/run_evals.py --model gpt-6-luna   # try another model

Keep a change only if the score holds or improves. A score can move a little by chance, so repeat a close one.
The database isn't used. Every answer and step is saved in evals/results/.
"""

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from app.ai import AiError
from app.config import settings
from app.prompts import Brand, Memory, PackError, Remake
from app.writer import Context, Step, write_post_text

EVALS = Path(__file__).parent.parent / "evals"
RESULTS = EVALS / "results"
AT_ONCE = 10


def remake_from(remake: dict) -> Remake:
    """previous is written as normal JSON in the eval file."""
    return Remake(**remake | {"previous": json.dumps(remake["previous"], indent=1, ensure_ascii=False)})


def run_topic(brand: Brand, sample: dict, model: str) -> dict:
    steps: list[Step] = []
    start = time.monotonic()
    problems, post_text, attempts, version = [], None, 0, ""
    context = Context(
        brand, sample["topic"], sample["notes"], steps.append, sample.get("type", "carousel"), model,
        memory=Memory(**sample.get("memory", {})),
        remake=remake_from(sample["remake"]) if "remake" in sample else None,
    )  # fmt: skip
    try:
        result = write_post_text(context)
    except (AiError, PackError) as error:
        problems = [str(error)]
    else:
        problems, attempts, version = list(result.problems), result.attempts, result.prompt.version
        post_text = result.post_text.model_dump() if result.post_text else None
        text = json.dumps(post_text, ensure_ascii=False).lower()
        if post_text and not any(word in text for word in sample["mention"]):
            problems.append(f"Never mentions any of: {', '.join(sample['mention'])}")
        for word in sample.get("avoid", []):  # what a lesson or the client's comment forbids
            if word in text:
                problems.append(f"Still says: {word}")
    return {
        "topic": sample["topic"],
        "type": sample.get("type", "carousel"),
        "passed": not problems,
        "first_try": not problems and attempts == 1,
        "attempts": attempts,
        "seconds": round(time.monotonic() - start, 1),
        "cost_usd": str(sum((step.cost_usd for step in steps), Decimal(0))),
        "problems": problems,
        "prompt_version": version,
        "post_text": post_text,
        "steps": [
            {
                "name": step.name,
                "attempt": step.attempt,
                "output": step.output,
                "error": step.error,
                "duration_ms": step.duration_ms,
                "cost_usd": str(step.cost_usd),
            }
            for step in steps
        ],
    }


def summary(run: dict) -> str:
    rows = run["topics"]
    cost = sum(Decimal(row["cost_usd"]) for row in rows)
    return (
        f"passed {sum(r['passed'] for r in rows)}/{len(rows)}, "
        f"first try {sum(r['first_try'] for r in rows)}/{len(rows)}, "
        f"cost ${cost:.4f}, model {run['model']}, prompt {run['prompt_version'] or '-'}"
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--set", default="dental", help="file name in evals/, without .json")
    parser.add_argument("--model", default=settings.openai_model)
    args = parser.parse_args()

    data = json.loads((EVALS / f"{args.set}.json").read_text(encoding="utf-8"))
    brand = Brand(**data["brand"])
    with ThreadPoolExecutor(AT_ONCE) as pool:
        rows = list(pool.map(lambda sample: run_topic(brand, sample, args.model), data["topics"]))

    run = {
        "model": args.model,
        "prompt_version": next((row["prompt_version"] for row in rows if row["prompt_version"]), ""),
        "topics": rows,
    }
    print(f"{'Topic':<42}{'Type':<10}{'Result':<8}{'Tries':>5}{'Seconds':>9}{'Cost $':>9}")
    for row in rows:
        result = "pass" if row["passed"] else "FAIL"
        print(f"{row['topic'][:40]:<42}{row['type']:<10}{result:<8}{row['attempts']:>5}{row['seconds']:>9}{float(row['cost_usd']):>9.4f}")
        for problem in row["problems"]:
            print(f"    - {problem}")

    RESULTS.mkdir(exist_ok=True)
    earlier = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(RESULTS.glob(f"{args.set}-*.json"))]
    earlier = [old for old in earlier if old["model"] == args.model] or earlier
    if earlier:
        print(f"\nBefore: {summary(earlier[-1])}")
    print(f"{'Now:   ' if earlier else chr(10) + 'Score: '} {summary(run)}")

    path = RESULTS / f"{args.set}-{datetime.now():%Y%m%d-%H%M%S}-{args.model}.json"
    path.write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"Saved:  {path}")
    return 0 if all(row["passed"] for row in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
