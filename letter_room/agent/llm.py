"""One Claude call, in any LLM_MODE, with cassettes.

live    calls the API
record  calls the API and saves the response as a cassette
replay  answers from the cassette, no API key; a missing cassette is an error

A cassette is keyed by sha256 of the whole request (model, prompt, catalog, schema, letter),
so changing any of them misses the old cassette instead of silently reusing it.
"""

import hashlib
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASSETTES = ROOT / "eval" / "cassettes"
# Refusals are re-run on another model inside the same call, routed by refusal category.
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class CassetteMiss(Exception):
    """Replay mode found no recorded response for this request."""


class LLMCallError(Exception):
    """The API call failed. `retryable` says whether trying again could help."""

    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


class Caller(Protocol):
    async def __call__(self, request: dict[str, Any]) -> dict[str, Any]: ...


def request_key(request: dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def cassette_dir() -> Path:
    return Path(os.environ.get("CASSETTE_DIR") or DEFAULT_CASSETTES)


def load_cassette(key: str, folder: Path | None = None) -> dict[str, Any]:
    path = (folder or cassette_dir()) / f"{key}.json"
    if not path.exists():
        raise CassetteMiss(f"no cassette {key[:12]}… in {path.parent}; record it first")
    return json.loads(path.read_text())["response"]


def save_cassette(
    key: str, request: dict[str, Any], response: dict[str, Any], folder: Path | None = None
) -> Path:
    folder = folder or cassette_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{key}.json"
    doc = {"key": key, "request": request, "response": response}
    # Write then rename, so two workers recording the same letter never leave half a file.
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    with os.fdopen(fd, "w") as f:
        json.dump(doc, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)
    return path


def response_text(response: dict[str, Any]) -> str:
    """The answer's text blocks, joined (thinking and fallback blocks are skipped)."""
    return "".join(b.get("text", "") for b in response.get("content", []) if b["type"] == "text")


_client = None


async def call_api(request: dict[str, Any]) -> dict[str, Any]:
    """POST /v1/messages. Maps SDK errors to LLMCallError(retryable=...)."""
    import anthropic

    global _client
    if _client is None:
        # The SDK retries 429/5xx/connection errors itself; the Hatchet task retries on top.
        _client = anthropic.AsyncAnthropic(timeout=40.0, max_retries=2)
    try:
        response = await _client.beta.messages.create(**request)
    except (anthropic.RateLimitError, anthropic.APIConnectionError) as e:
        raise LLMCallError(f"{type(e).__name__}: {e}", retryable=True) from e
    except anthropic.APIStatusError as e:
        raise LLMCallError(
            f"{e.status_code} {type(e).__name__}: {e.message}", retryable=e.status_code >= 500
        ) from e
    return response.to_dict()


async def complete(
    request: dict[str, Any], mode: str, caller: Caller | None = None
) -> tuple[str, dict[str, Any]]:
    """Returns (cassette key, response as a dict)."""
    key = request_key(request)
    if mode == "replay":
        return key, load_cassette(key)
    if mode not in ("live", "record"):
        raise ValueError(f"complete() does not handle LLM_MODE={mode}")
    response = await (caller or call_api)(request)
    if mode == "record":
        save_cassette(key, request, response)
    return key, response
