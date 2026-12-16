"""Provider-independent model gateway and router.

Business logic asks for a *purpose* (intent, extraction, answer) at a *data sensitivity*; the router picks an
enabled, configured, healthy profile approved for that sensitivity, with ordered fallbacks.

Providers:
  * ``anthropic``      - Claude via the official Anthropic SDK (key from ANTHROPIC_API_KEY, never stored in DB).
  * ``openai_compat``  - any OpenAI-compatible chat endpoint, e.g. a self-hosted vLLM server.
  * ``deterministic``  - no model at all. Callers fall back to their rule-based implementation and label the
                         output ``method=rules``. It never fabricates "model output".
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Protocol

import httpx
from jsonschema import Draft202012Validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.contracts.outcome import DataSensitivity
from app.core.config import get_settings
from app.core.exceptions import ConfigurationError, ModelProviderError
from app.core.logging import get_logger
from app.core.util import new_id
from app.persistence.models import ModelProfile, ModelUsage

log = get_logger(__name__)

PURPOSES = ["intent", "planning", "extraction", "answer", "summarization", "vision", "speech", "embedding",
            "rerank"]


@dataclass
class StructuredResult:
    data: dict[str, Any]
    provider: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


class Provider(Protocol):
    kind: str

    def generate_structured(self, *, system: str, prompt: str, schema: dict, max_tokens: int) -> StructuredResult: ...
    def health(self) -> dict: ...


class DeterministicProvider:
    kind = "deterministic"

    def __init__(self, model: str = "rules-v1"):
        self.model = model

    def generate_structured(self, **_: Any) -> StructuredResult:
        raise ConfigurationError("The deterministic provider does not generate text; use the rule-based path")

    def health(self) -> dict:
        return {"ok": True, "detail": "deterministic rule engine (no LLM)"}


class AnthropicProvider:
    kind = "anthropic"

    def __init__(self, model: str, api_key: str | None, settings: dict):
        if not api_key:
            raise ConfigurationError("ANTHROPIC_API_KEY is not set; the Anthropic profile is unavailable")
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic(api_key=api_key, timeout=settings.get("timeout_seconds", 120),
                                          max_retries=2)
        self.model = model
        self.effort = settings.get("effort", "medium")
        self.use_fallbacks = settings.get("server_side_fallbacks", True)

    def generate_structured(self, *, system: str, prompt: str, schema: dict, max_tokens: int) -> StructuredResult:
        a = self._anthropic
        kwargs: dict[str, Any] = dict(
            model=self.model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": prompt}],
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        )
        try:
            if self.use_fallbacks:
                resp = self.client.beta.messages.create(betas=["server-side-fallback-2026-07-01"],
                                                        fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except a.AuthenticationError as exc:
            raise ConfigurationError("Anthropic rejected the API key") from exc
        except a.RateLimitError as exc:
            raise ModelProviderError("Anthropic rate limit reached") from exc
        except a.APIStatusError as exc:
            raise ModelProviderError(f"Anthropic API error {exc.status_code}") from exc
        except a.APIConnectionError as exc:
            raise ModelProviderError("Could not reach the Anthropic API") from exc
        except a.AnthropicError as exc:  # any other SDK error: fail this route, let routing fall back
            raise ModelProviderError(f"Anthropic SDK error: {type(exc).__name__}") from exc
        if resp.stop_reason == "refusal":
            raise ModelProviderError("The model declined this request", details={"stop_reason": "refusal"})
        if resp.stop_reason == "max_tokens":
            raise ModelProviderError("Model output was truncated (max_tokens)")
        text = next((b.text for b in resp.content if getattr(b, "type", None) == "text"), None)
        if text is None:
            raise ModelProviderError("Model returned no text block")
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ModelProviderError("Model returned invalid JSON") from exc
        return StructuredResult(data, "anthropic", resp.model, resp.usage.input_tokens, resp.usage.output_tokens)

    def health(self) -> dict:
        """Authenticated metadata lookup for the configured model; makes no generation request."""
        a = self._anthropic
        try:
            m = self.client.models.retrieve(self.model)
        except a.AuthenticationError:
            return {"ok": False, "error": "Anthropic rejected the API key"}
        except a.NotFoundError:
            return {"ok": False, "error": f"Model {self.model} is not available to this key"}
        except a.APIConnectionError:
            return {"ok": False, "error": "Could not reach the Anthropic API"}
        except a.AnthropicError as exc:
            return {"ok": False, "error": f"Anthropic error: {type(exc).__name__}"}
        return {"ok": True, "model": m.id}


class OpenAICompatProvider:
    """Client for OpenAI-compatible /chat/completions servers: self-hosted (vLLM) or hosted APIs (e.g. Groq).

    Output is always validated against the requested JSON Schema here, so a model that ignores the schema fails
    this route (and routing falls back) instead of passing malformed data to a capability.
    """

    kind = "openai_compat"

    def __init__(self, model: str, base_url: str | None, api_key: str | None, settings: dict,
                 label: str = "self-hosted model endpoint", require_key: bool = False):
        if not base_url:
            raise ConfigurationError(f"No base URL configured; the {label} profile is unavailable")
        if require_key and not api_key:
            raise ConfigurationError(f"No API key configured; the {label} profile is unavailable")
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.label = label
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.timeout = settings.get("timeout_seconds", 120)

    def _post(self, body: dict) -> httpx.Response:
        for attempt in range(2):
            try:
                r = httpx.post(f"{self.base_url}/chat/completions", json=body, headers=self.headers,
                               timeout=self.timeout)
            except httpx.HTTPError as exc:
                raise ModelProviderError(f"Could not reach the {self.label}") from exc
            # Free tiers rate-limit per minute: wait once if the server asks for a short pause.
            wait = _retry_after_seconds(r) if r.status_code == 429 and attempt == 0 else None
            if wait is None or wait > 10:
                return r
            time.sleep(wait)
        return r

    @staticmethod
    def _error_text(r: httpx.Response) -> str:
        try:  # provider error messages only (never request content)
            return str((r.json().get("error") or {}).get("message", ""))[:200]
        except Exception:  # noqa: BLE001
            return ""

    def generate_structured(self, *, system: str, prompt: str, schema: dict, max_tokens: int) -> StructuredResult:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": prompt}]
        body = {"model": self.model, "max_tokens": max_tokens, "temperature": 0, "messages": messages,
                "response_format": {"type": "json_schema", "json_schema": {"name": "output", "schema": schema}}}
        r = self._post(body)
        if r.status_code == 400:  # model/server without json_schema support: JSON-object mode + schema in prompt
            body["response_format"] = {"type": "json_object"}
            body["messages"] = [{"role": "system", "content": system + "\n\nRespond with a single JSON object that "
                                 "validates against this JSON Schema:\n" + json.dumps(schema)},
                                {"role": "user", "content": prompt}]
            r = self._post(body)
        if r.status_code == 401:
            raise ConfigurationError(f"The {self.label} rejected the API key")
        if r.status_code == 429:
            raise ModelProviderError(f"The {self.label} rate limit was reached")
        if r.status_code >= 400:
            raise ModelProviderError(f"The {self.label} returned {r.status_code}: {self._error_text(r)}")
        payload = r.json()
        try:
            choice = payload["choices"][0]
            if choice.get("finish_reason") == "length":
                raise ModelProviderError("Model output was truncated (max_tokens)")
            data = json.loads(choice["message"]["content"])
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise ModelProviderError(f"The {self.label} returned malformed output") from exc
        errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda e: list(e.path))
        if errors:
            raise ModelProviderError("Model output did not match the required schema",
                                     details={"errors": [e.message[:200] for e in errors[:5]]})
        usage = payload.get("usage") or {}
        return StructuredResult(data, "openai_compat", payload.get("model") or self.model,
                                usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0))

    def health(self) -> dict:
        try:
            r = httpx.get(f"{self.base_url}/models", headers=self.headers, timeout=10)
        except httpx.HTTPError:
            return {"ok": False, "error": f"Could not reach the {self.label}"}
        if r.status_code == 401:
            return {"ok": False, "error": "API key rejected"}
        if r.status_code >= 400:
            return {"ok": False, "error": f"HTTP {r.status_code}"}
        ids = {m.get("id") for m in (r.json().get("data") or [])}
        if ids and self.model not in ids:
            return {"ok": False, "error": f"Model {self.model} is not offered by this endpoint"}
        return {"ok": True, "model": self.model}


def _retry_after_seconds(r: httpx.Response) -> float | None:
    try:
        return max(0.0, float(r.headers.get("retry-after", "")))
    except ValueError:
        return None


def _setting(name: str | None) -> str | None:
    """Read a secret/setting by env-var name from the process env or backend/.env (via Settings)."""
    if not name:
        return None
    return os.environ.get(name) or getattr(get_settings(), name.lower(), None)


def build_provider(profile: ModelProfile) -> Provider:
    s = get_settings()
    if profile.provider == "deterministic":
        return DeterministicProvider(profile.model)
    ps = profile.settings or {}
    if profile.provider == "anthropic":
        return AnthropicProvider(profile.model, _setting(profile.secret_ref or "ANTHROPIC_API_KEY"), ps)
    if profile.provider == "openai_compat" and ps.get("hosted"):  # third-party API, configured by env
        return OpenAICompatProvider(_setting(ps.get("model_setting")) or profile.model,
                                    _setting(ps.get("base_url_setting")), _setting(profile.secret_ref), ps,
                                    label="hosted LLM API", require_key=True)
    if profile.provider == "openai_compat":
        key = _setting(profile.secret_ref) if profile.secret_ref else s.openai_compat_api_key
        return OpenAICompatProvider(s.openai_compat_model or profile.model or "default",
                                    ps.get("base_url") or s.openai_compat_base_url, key, ps)
    raise ConfigurationError(f"Unknown provider '{profile.provider}'")


@dataclass
class Route:
    profile: ModelProfile
    provider: Provider

    @property
    def deterministic(self) -> bool:
        return self.provider.kind == "deterministic"

    def describe(self) -> dict:
        return {"profile": self.profile.name, "provider": self.profile.provider, "model": self.profile.model,
                "deterministic": self.deterministic}


def candidate_routes(db: Session, purpose: str, sensitivity: str) -> tuple[list[Route], list[dict]]:
    """Return usable routes in priority order and the reasons other profiles were skipped."""
    rank = DataSensitivity(sensitivity).rank
    routes, skipped = [], []
    profiles = db.scalars(select(ModelProfile).where(ModelProfile.enabled.is_(True))
                          .order_by(ModelProfile.priority)).all()
    for p in profiles:
        if purpose not in (p.purposes or []):
            continue
        if DataSensitivity(p.max_sensitivity).rank < rank:
            skipped.append({"profile": p.name, "reason": f"not approved for {sensitivity} data"})
            continue
        if p.provider == "deterministic" and not get_settings().allow_deterministic_provider:
            skipped.append({"profile": p.name, "reason": "deterministic provider disabled"})
            continue
        try:
            routes.append(Route(p, build_provider(p)))
        except ConfigurationError as exc:
            skipped.append({"profile": p.name, "reason": exc.message})
    return routes, skipped


def call_structured(db: Session, *, purpose: str, sensitivity: str, system: str, prompt: str, schema: dict,
                    max_tokens: int = 8000, task_id: str | None = None, run_id: str | None = None
                    ) -> tuple[StructuredResult | None, dict]:
    """Try LLM routes in order. Returns (result, routing_info); result is None when only rules are available."""
    routes, skipped = candidate_routes(db, purpose, sensitivity)
    info: dict[str, Any] = {"purpose": purpose, "sensitivity": sensitivity, "skipped": skipped, "attempts": []}
    for route in routes:
        if route.deterministic:
            info["selected"] = route.describe()
            return None, info
        started = time.monotonic()
        try:
            res = route.provider.generate_structured(system=system, prompt=prompt, schema=schema,
                                                     max_tokens=max_tokens)
            _usage(db, route, purpose, task_id, run_id, started, "ok", res)
            info["selected"] = route.describe()
            return res, info
        except (ModelProviderError, ConfigurationError) as exc:
            _usage(db, route, purpose, task_id, run_id, started, "error", None, exc.message)
            info["attempts"].append({"profile": route.profile.name, "error": exc.message})
            log.warning("model route failed", extra={"ctx": {"profile": route.profile.name, "error": exc.message}})
    if not get_settings().allow_deterministic_provider or not any(r.deterministic for r in routes):
        raise ConfigurationError("No approved model is available for this purpose and data sensitivity",
                                 details=info)
    return None, info


def _usage(db: Session, route: Route, purpose: str, task_id, run_id, started: float, status: str,  # noqa: ANN001
           res: StructuredResult | None, error: str | None = None) -> None:
    db.add(ModelUsage(id=new_id("mu"), profile_id=route.profile.id, provider=route.profile.provider,
                      model=route.profile.model, purpose=purpose, task_id=task_id, run_id=run_id,
                      input_tokens=res.input_tokens if res else 0, output_tokens=res.output_tokens if res else 0,
                      latency_ms=int((time.monotonic() - started) * 1000), status=status, error=error))
