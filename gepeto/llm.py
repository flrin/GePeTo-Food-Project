"""The local language model: Qwen2.5-3B-Instruct (Q4_K_M) through Ollama's HTTP API.

The controller sends the conversation and a JSON schema; Ollama constrains the
output to that schema (structured outputs), so every reply parses as one action.
Settings are fixed (temperature 0, fixed seed) so a rerun on the same machine
gives the same actions, and they are written into every evaluation report.

    ollama pull qwen2.5:3b       # or: docker run ... ollama/ollama, see the README
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import httpx

from .config import Settings

OPTIONS = {
    "temperature": 0,
    "seed": 7,
    "num_ctx": 8192,     # system prompt + context + up to six tool results
    "num_predict": 400,  # one action; answers are short
}
KEEP_ALIVE = "30m"
TIMEOUT_S = 180         # one model call on a laptop CPU, including a cold load


class ModelUnavailable(Exception):
    """Ollama is not running, the model is not pulled, or the call timed out."""


@dataclass
class ModelReply:
    content: str
    prompt_tokens: int | None = None
    output_tokens: int | None = None
    duration_ms: int = 0


@dataclass
class OllamaChat:
    url: str = Settings.ollama_url
    model: str = Settings.model_name
    options: dict = field(default_factory=lambda: dict(OPTIONS))
    timeout: float = TIMEOUT_S

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> "OllamaChat":
        settings = settings or Settings.from_environment()
        return cls(url=settings.ollama_url, model=settings.model_name)

    async def chat(self, messages: list[dict], schema: dict) -> ModelReply:
        payload = {"model": self.model, "messages": messages, "format": schema, "stream": False,
                   "options": self.options, "keep_alive": KEEP_ALIVE}
        started = time.perf_counter()
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as client:
                response = await client.post(f"{self.url}/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            raise ModelUnavailable(f"the model did not answer within {self.timeout:.0f} s") from exc
        except httpx.HTTPError as exc:
            raise ModelUnavailable(f"Ollama is not reachable at {self.url} ({type(exc).__name__})") from exc
        if response.status_code != 200:
            detail = response.text[:200]
            raise ModelUnavailable(f"Ollama returned {response.status_code}: {detail}")
        body = response.json()
        return ModelReply(
            content=body.get("message", {}).get("content", ""),
            prompt_tokens=body.get("prompt_eval_count"),
            output_tokens=body.get("eval_count"),
            duration_ms=round((time.perf_counter() - started) * 1000),
        )

    async def describe(self) -> dict:
        """Exact model build, for reports: name, digest, quantization, Ollama version."""
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                version = (await client.get(f"{self.url}/api/version")).json().get("version")
                tags = (await client.get(f"{self.url}/api/tags")).json().get("models", [])
                show = (await client.post(f"{self.url}/api/show", json={"model": self.model})).json()
        except httpx.HTTPError as exc:
            raise ModelUnavailable(f"Ollama is not reachable at {self.url} ({type(exc).__name__})") from exc
        digest = next((m.get("digest") for m in tags if m.get("name") == self.model), None)
        if digest is None:
            raise ModelUnavailable(f"{self.model} is not pulled: run `ollama pull {self.model}`")
        details = show.get("details", {})
        return {"name": self.model, "digest": digest, "family": details.get("family"),
                "parameter_size": details.get("parameter_size"),
                "quantization": details.get("quantization_level"), "format": details.get("format"),
                "ollama_version": version, "options": self.options}
