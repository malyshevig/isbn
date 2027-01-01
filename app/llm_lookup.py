"""LLM fallback: an OpenAI-compatible agent with web search (Yandex/Google)."""

import asyncio
import importlib
import json
import logging
import re

from ddgs import DDGS
from ddgs.engines import ENGINES
from langfuse import observe
from langfuse.openai import AsyncOpenAI

from .config import Settings
from .resilience import (
    CircuitBreaker,
    RetryPolicy,
    retry_with_backoff,
)

logger = logging.getLogger(__name__)

# Shared circuit breaker + retry policy for all LLM calls. Built lazily from
# settings so the breaker state persists across requests (fail fast while down).
_breaker: CircuitBreaker | None = None
_retry: RetryPolicy | None = None


def _resilience() -> tuple[CircuitBreaker, RetryPolicy]:
    global _breaker, _retry
    if _breaker is None or _retry is None:
        s = Settings()
        _breaker = CircuitBreaker(
            "llm",
            failure_threshold=s.cb_failure_threshold,
            recovery_timeout=s.cb_recovery_timeout,
            success_threshold=s.cb_success_threshold,
        )
        _retry = RetryPolicy(
            max_attempts=s.retry_max_attempts,
            base_delay=s.retry_base_delay,
            max_delay=s.retry_max_delay,
        )
    return _breaker, _retry


# ddgs marks some engines (yandex, google) as disabled, so they are missing from
# the ENGINES registry. Register the ones we want to use on demand.
_EXTRA_ENGINES = {
    "yandex": ("ddgs.engines.yandex", "Yandex"),
    "google": ("ddgs.engines.google", "Google"),
}


def _register_engines(names: list[str]) -> None:
    """Make disabled ddgs engines available to the backend selector."""
    for name in names:
        if name in ENGINES["text"]:
            continue
        mod_name, cls_name = _EXTRA_ENGINES.get(name, (None, None))
        if not mod_name:
            continue
        try:
            module = importlib.import_module(mod_name)
            ENGINES["text"][name] = getattr(module, cls_name)
        except Exception:
            logger.warning("Could not register search engine %r", name)

SYSTEM_PROMPT = """\
You are a book metadata assistant. You receive an ISBN and must find accurate
information about the book it identifies.

Use the web_search tool to look up the ISBN (try queries like the ISBN itself,
the ISBN with the word "book", or the title you discover). Prefer reliable
sources: publisher pages, Goodreads, Open Library, Google Books, bookstores.

When you are confident about the book, respond with a single JSON object and
nothing else, using exactly these fields:
{
  "found": true,
  "title": "...",
  "authors": ["..."],
  "publisher": "...",
  "year": 2005,
  "description": "...",
  "cover_url": "...",
  "language": "en"
}

Rules:
- "year" must be an integer (publication year of the edition you found).
- Use null for fields you cannot determine.
- Do not invent data. If after searching you cannot identify the book with
  reasonable confidence, respond with {"found": false}.
"""

WEB_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "web_search",
        "description": "Search the web and return top results.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Search query, e.g. an ISBN or a book title.",
                }
            },
            "required": ["query"],
        },
    },
}


def web_search(query: str, max_results: int, backends: str = "yandex", retries: int = 2) -> list[dict]:
    """Blocking web search via the configured ddgs backends; returns result dicts."""
    names = [b.strip() for b in backends.split(",") if b.strip()]
    _register_engines(names)
    backend = ",".join(names) if names else "auto"
    raw: list = []
    for attempt in range(max(1, retries)):
        try:
            with DDGS() as ddgs:
                raw = ddgs.text(query, backend=backend, max_results=max_results) or []
            break
        except Exception:
            if attempt >= retries - 1:
                logger.exception("Web search failed for query: %s (backends=%s)", query, backend)
                return []
    results = []
    for item in raw:
        results.append(
            {
                "title": item.get("title"),
                "url": item.get("href") or item.get("url"),
                "snippet": item.get("body"),
            }
        )
    return results


def _extract_json(text: str) -> dict | None:
    """Extract the first JSON object from a model response."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    start = text.find("{")
    if start == -1:
        return None
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    data = json.loads(text[start : i + 1])
                except json.JSONDecodeError:
                    return None
                return data if isinstance(data, dict) else None
    return None


def _to_book_info(isbn: str, data: dict) -> dict | None:
    if data.get("found") is False:
        return None
    title = (data.get("title") or "").strip() or None
    if title is None:
        return None
    authors = data.get("authors") or []
    if isinstance(authors, str):
        authors = [authors]
    authors = [str(a).strip() for a in authors if str(a).strip()]
    year = data.get("year")
    if isinstance(year, str) and year.isdigit():
        year = int(year)
    if not isinstance(year, int):
        year = None
    return {
        "isbn": isbn,
        "title": title,
        "authors": authors,
        "publisher": (data.get("publisher") or "").strip() or None,
        "year": year,
        "description": (data.get("description") or "").strip() or None,
        "cover_url": (data.get("cover_url") or "").strip() or None,
        "language": (data.get("language") or "").strip() or None,
        "source": "llm",
    }


def _client(settings: Settings) -> AsyncOpenAI:
    return AsyncOpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key or "not-needed",
        timeout=settings.llm_timeout,
    )


async def _chat(
    client: AsyncOpenAI,
    settings: Settings,
    messages: list,
    tools: list | None = None,
):
    """Chat completion with retry + backoff for transient provider errors."""
    _, retry = _resilience()

    async def _call():
        kwargs = {
            "model": settings.llm_model,
            "messages": messages,
            "temperature": settings.llm_temperature,
        }
        if tools is not None:
            kwargs["tools"] = tools
        return await client.chat.completions.create(**kwargs)

    return await retry_with_backoff(_call, retry, description="LLM completion")


async def _agent_lookup(isbn: str, settings: Settings) -> dict | None:
    """Tool-calling agent loop: the model searches the web until it answers."""
    client = _client(settings)
    messages: list = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"Find book metadata for ISBN {isbn}."},
    ]
    for _ in range(settings.llm_max_iterations):
        response = await _chat(client, settings, messages, tools=[WEB_SEARCH_TOOL])
        message = response.choices[0].message
        if not message.tool_calls:
            data = _extract_json(message.content or "")
            return _to_book_info(isbn, data) if data else None
        messages.append(message)
        for call in message.tool_calls:
            content = "{}"
            if call.function.name == "web_search":
                try:
                    args = json.loads(call.function.arguments or "{}")
                except json.JSONDecodeError:
                    args = {}
                query = str(args.get("query") or isbn)
                results = await asyncio.to_thread(
                    web_search, query, settings.search_max_results, settings.search_backends
                )
                content = json.dumps(results, ensure_ascii=False)
            messages.append(
                {"role": "tool", "tool_call_id": call.id, "content": content}
            )
    logger.warning(
        "LLM agent exceeded %d iterations for %s",
        settings.llm_max_iterations,
        isbn,
    )
    return None


async def _single_shot_lookup(isbn: str, settings: Settings) -> dict | None:
    """Fallback for endpoints without tool support: search first, then ask."""
    results = await asyncio.to_thread(
        web_search, f"{isbn} book", settings.search_max_results, settings.search_backends
    )
    client = _client(settings)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                f"Find book metadata for ISBN {isbn}.\n\n"
                f"Web search results:\n{json.dumps(results, ensure_ascii=False)}\n\n"
                "Respond with the JSON object described in your instructions."
            ),
        },
    ]
    response = await _chat(client, settings, messages)
    data = _extract_json(response.choices[0].message.content or "")
    return _to_book_info(isbn, data) if data else None


@observe()
async def lookup(isbn: str, settings: Settings) -> dict | None:
    """LLM fallback lookup. Returns a BookInfo dict, None, or raises LookupError.

    Wrapped in a circuit breaker: if the LLM provider keeps failing we stop
    calling it and raise CircuitOpenError (mapped to 503) instead of piling on
    more doomed requests.
    """
    breaker, _ = _resilience()

    async def _do_lookup() -> dict | None:
        try:
            return await _agent_lookup(isbn, settings)
        except Exception:
            logger.exception(
                "LLM agent lookup failed for %s; trying single-shot mode", isbn
            )
        try:
            return await _single_shot_lookup(isbn, settings)
        except Exception:
            logger.exception("LLM single-shot lookup failed for %s", isbn)
            raise LookupError(f"LLM lookup failed for {isbn}") from None

    return await breaker.call(_do_lookup)