"""Writes the text of one post, as a LangGraph graph:

build_prompt -> write_text -> check -> done
                    ^           |
                    +-- retry --+   with the exact problems, at most 2 times

Nothing here touches the database: on_step receives every finished step, so the caller can save it.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from pydantic import ValidationError

from app.ai import AiError, Answer, Usage, ask
from app.checker import PostText, check
from app.prompts import (
    NO_MEMORY,
    Brand,
    Memory,
    Prompt,
    Remake,
    build_prompt,
    build_request,
)

MAX_RETRIES = 2


@dataclass(frozen=True)
class Step:
    """One finished step, for the trace."""

    name: str
    attempt: int
    input: str
    output: str
    duration_ms: int
    prompt_version: str
    usage: Usage | None = None
    error: str | None = None

    @property
    def cost_usd(self) -> Decimal:
        return self.usage.cost_usd if self.usage else Decimal(0)


@dataclass(frozen=True)
class Context:
    """What the steps need but don't change."""

    brand: Brand
    topic: str
    notes: str
    on_step: Callable[[Step], None]
    post_type: str = "carousel"
    model: str | None = None
    memory: Memory = NO_MEMORY
    remake: Remake | None = None


class State(TypedDict):
    prompt: Prompt
    attempt: int
    answer: str
    post_text: PostText | None
    problems: list[str]


@dataclass(frozen=True)
class Result:
    post_text: PostText | None
    problems: list[str]  # empty when the text can be used
    attempts: int
    prompt: Prompt


def ms_since(start: float) -> int:
    return round((time.monotonic() - start) * 1000)


def build_step(state: State, runtime: Runtime[Context]) -> dict:
    start, context = time.monotonic(), runtime.context
    prompt = build_prompt(
        context.brand, context.topic, context.notes, context.post_type, context.memory, context.remake
    )
    context.on_step(
        Step("build_prompt", 1, f"Topic: {context.topic}", prompt.instructions, ms_since(start), prompt.version)
    )
    return {"prompt": prompt, "attempt": 0, "answer": "", "post_text": None, "problems": []}


def write_step(state: State, runtime: Runtime[Context]) -> dict:
    start, context = time.monotonic(), runtime.context
    prompt, attempt = state["prompt"], state["attempt"] + 1
    request = build_request(context.topic, context.notes, state["answer"], state["problems"], context.remake)

    def finish(answer: Answer | None, error: str | None = None) -> None:
        text, usage = (answer.text, answer.usage) if answer else ("", None)
        context.on_step(Step("write_text", attempt, request, text, ms_since(start), prompt.version, usage, error))

    try:
        answer = ask(prompt.instructions, request, PostText, context.model)
    except AiError as error:
        finish(None, str(error))
        raise
    if answer.refused:
        message = "The AI refused to write this post. Change the topic or notes."
        finish(answer, message)
        raise AiError(message)
    finish(answer)
    return {"attempt": attempt, "answer": answer.text}


def check_step(state: State, runtime: Runtime[Context]) -> dict:
    start, context = time.monotonic(), runtime.context
    try:
        post_text = PostText.model_validate_json(state["answer"])
    except ValidationError:
        post_text, problems = None, ["The answer was cut off or not in the required format."]
    else:
        problems = check(post_text, state["prompt"].rules)
    context.on_step(
        Step(
            "check",
            state["attempt"],
            state["answer"],
            "Passed" if not problems else "Failed",
            ms_since(start),
            state["prompt"].version,
            error="\n".join(problems) or None,
        )
    )
    return {"post_text": post_text, "problems": problems}


def after_check(state: State) -> str:
    return "write_text" if state["problems"] and state["attempt"] <= MAX_RETRIES else END


builder = StateGraph(State, context_schema=Context)
builder.add_node("build_prompt", build_step)
builder.add_node("write_text", write_step)
builder.add_node("check", check_step)
builder.add_edge(START, "build_prompt")
builder.add_edge("build_prompt", "write_text")
builder.add_edge("write_text", "check")
builder.add_conditional_edges("check", after_check, ["write_text", END])
graph = builder.compile()


def write_post_text(context: Context) -> Result:
    """Raises AiError or PackError when it can't run at all. Otherwise look at the result's problems."""
    state = graph.invoke({}, context=context)
    return Result(state["post_text"], state["problems"], state["attempt"], state["prompt"])
