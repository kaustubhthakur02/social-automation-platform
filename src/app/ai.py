"""The only file that talks to OpenAI. To change provider, change this file."""

import logging
from dataclasses import dataclass
from decimal import Decimal

import openai
from pydantic import BaseModel

from app.config import settings

log = logging.getLogger("ai")
PROVIDER = "openai"
TIMEOUT_SECONDS = 60
SDK_RETRIES = 2  # for network errors and busy servers; wrong answers are retried in writer.py
MAX_OUTPUT_TOKENS = 6000  # includes the model's hidden thinking

# US dollars per million tokens: input, cached input, cache write, output.
# From https://developers.openai.com/api/docs/pricing on 2026-12-28. Add a model here before using it.
PRICES = {
    "gpt-6.2-sol": ("2.00", "0.10", "2.50", "10.00"),
    "gpt-6.1-terra": ("1.00", "0.05", "1.25", "5.00"),
    "gpt-6-luna": ("0.10", "0.01", "0.125", "0.50"),
}


class AiError(Exception):
    """The call failed, and trying again right away won't help. The message is shown to the admin."""


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int
    cached_tokens: int
    cache_write_tokens: int
    output_tokens: int

    @property
    def cost_usd(self) -> Decimal:
        normal, cached, write, output = map(Decimal, PRICES[self.model])
        fresh = self.input_tokens - self.cached_tokens - self.cache_write_tokens
        total = (
            fresh * normal
            + self.cached_tokens * cached
            + self.cache_write_tokens * write
            + self.output_tokens * output
        )
        return total / 1_000_000


@dataclass(frozen=True)
class Answer:
    text: str
    usage: Usage
    refused: bool = False


def ask(instructions: str, request: str, shape: type[BaseModel], model: str | None = None) -> Answer:
    """One call. The text is JSON in the given shape, unless the answer was cut off or refused."""
    model = model or settings.openai_model
    if model not in PRICES:
        raise AiError(f"No price is set for the model '{model}'. Add it to PRICES in ai.py.")
    if not settings.openai_api_key:
        raise AiError("OPENAI_API_KEY is missing in .env.")
    if settings.openai_api_key.startswith("sk-ant-"):  # don't send another company's key to OpenAI
        raise AiError("OPENAI_API_KEY in .env is an Anthropic (Claude) key. Put your OpenAI key there.")

    try:
        with openai.OpenAI(
            api_key=settings.openai_api_key, timeout=TIMEOUT_SECONDS, max_retries=SDK_RETRIES
        ) as client:
            response = client.responses.create(
                model=model,
                instructions=instructions,
                input=request,
                reasoning={"effort": "low"},
                max_output_tokens=MAX_OUTPUT_TOKENS,
                store=False,  # OpenAI doesn't keep the answer for later viewing
                text={
                    "format": {
                        "type": "json_schema",
                        "name": shape.__name__,
                        "schema": shape.model_json_schema(),
                        "strict": True,
                    }
                },
            )
    except openai.AuthenticationError as error:
        raise AiError("OpenAI rejected the API key. Check OPENAI_API_KEY in .env.") from error
    except openai.RateLimitError as error:
        raise AiError("OpenAI is over its limit. Check the credit on your OpenAI account, or try later.") from error
    except openai.APIConnectionError as error:  # includes timeouts
        raise AiError("Could not reach OpenAI in time. Try again.") from error
    except openai.APIStatusError as error:
        log.error("OpenAI error %s, code %s", error.status_code, error.code)
        raise AiError(f"OpenAI returned an error ({error.status_code}). Try again later.") from error

    details = response.usage.input_tokens_details
    usage = Usage(
        model=model,
        input_tokens=response.usage.input_tokens,
        cached_tokens=details.cached_tokens or 0,
        cache_write_tokens=getattr(details, "cache_write_tokens", 0) or 0,
        output_tokens=response.usage.output_tokens,
    )
    refused = any(
        part.type == "refusal" for item in response.output if item.type == "message" for part in item.content
    )
    return Answer(response.output_text, usage, refused)
