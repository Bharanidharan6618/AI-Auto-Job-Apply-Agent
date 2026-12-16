"""Talks to the Gemini API over plain HTTPS (no extra SDK needed).

Every failure becomes a clean AppError. The API key is only ever sent in a
header, and is never logged or placed in an error message."""
import json
import logging
import re
import time
from abc import ABC, abstractmethod

import httpx

from app.core.config import settings
from app.core.exceptions import AppError

logger = logging.getLogger(__name__)

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
MODEL_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,80}$")  # the name goes into the URL
RETRYABLE = {500, 503, 504}


class LLMClient(ABC):
    name: str

    @abstractmethod
    def generate_json(self, system: str, prompt: str, schema: dict) -> str:
        """Return the model's reply text (expected to be JSON)."""


def _not_configured(message: str) -> AppError:
    return AppError(503, "llm_not_configured", message)


class GeminiClient(LLMClient):
    def __init__(
        self, api_key: str | None, model: str | None, *, timeout: float = 60.0,
        max_retries: int = 2, backoff: float = 1.0, structured: bool = True,
        max_output_tokens: int = 8192, transport: httpx.BaseTransport | None = None,
    ):
        if not api_key or api_key.strip() in ("", "replace-later"):
            raise _not_configured("GEMINI_API_KEY is not set. Add your key to .env.")
        if not model or not MODEL_RE.match(model):
            raise _not_configured("GEMINI_MODEL is missing or not a valid model name.")
        self.name = model
        self._key, self._max_retries, self._backoff = api_key.strip(), max_retries, backoff
        self._structured, self._max_tokens = structured, max_output_tokens
        self._http = {"timeout": httpx.Timeout(timeout, connect=10.0), "transport": transport}

    def generate_json(self, system: str, prompt: str, schema: dict) -> str:
        config: dict = {"maxOutputTokens": self._max_tokens}
        if self._structured:
            config["responseFormat"] = {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": config,
        }
        return self._extract_text(self._post(body).json())

    def _post(self, body: dict) -> httpx.Response:
        url = f"{BASE_URL}/{self.name}:generateContent"
        headers = {"x-goog-api-key": self._key, "Content-Type": "application/json"}
        delay = self._backoff
        with httpx.Client(**self._http) as client:
            for attempt in range(self._max_retries + 1):
                last = attempt == self._max_retries
                try:
                    response = client.post(url, json=body, headers=headers)
                except httpx.TimeoutException:
                    if last:
                        raise AppError(504, "llm_timeout", "The AI service took too long to answer. Try again.")
                except httpx.HTTPError as exc:
                    logger.warning("Gemini network error (%s)", type(exc).__name__)
                    if last:
                        raise AppError(503, "llm_unreachable", "Could not reach the AI service.")
                else:
                    if response.status_code < 400:
                        return response
                    if response.status_code not in RETRYABLE or last:
                        raise self._map_error(response)
                time.sleep(delay)
                delay *= 2
        raise AppError(503, "llm_unavailable", "The AI service is unavailable.")  # pragma: no cover

    @staticmethod
    def _map_error(response: httpx.Response) -> AppError:
        code = response.status_code
        try:
            error = response.json().get("error", {})
        except ValueError:
            error = {}
        status = error.get("status", "")
        details = error.get("details") or []
        reasons = {d.get("reason") for d in details if isinstance(d, dict)}
        logger.warning("Gemini returned HTTP %s (%s)", code, status)

        if code == 429:
            hint = ""
            for detail in details:
                delay = detail.get("retryDelay") if isinstance(detail, dict) else None
                if delay:
                    hint = f" Try again in about {delay}."
            return AppError(
                429, "llm_quota_exceeded",
                "The AI quota or rate limit was reached (free tiers have per-minute and "
                "per-day limits)." + hint,
            )
        if "API_KEY_INVALID" in reasons:
            return AppError(502, "llm_access_denied", "The Gemini API key is not valid.")
        if code in (401, 403):
            return AppError(502, "llm_access_denied",
                            "Access denied: check the API key and that your project may use this model.")
        if code == 402:
            return AppError(502, "llm_billing", "The AI account has no credit left.")
        if code == 404:
            return AppError(502, "llm_model_not_found",
                            "The model was not found for your project. Check GEMINI_MODEL in AI Studio.")
        if code == 400 and status == "FAILED_PRECONDITION":
            return AppError(502, "llm_region", "The Gemini free tier is not available in your country.")
        if code == 400:
            return AppError(502, "llm_bad_request",
                            "The AI service rejected the request. Check GEMINI_MODEL; "
                            "if it persists try GEMINI_STRUCTURED_OUTPUT=false.")
        return AppError(503, "llm_unavailable", "The AI service is temporarily unavailable. Try again later.")

    @staticmethod
    def _extract_text(data: dict) -> str:
        block = (data.get("promptFeedback") or {}).get("blockReason")
        if block:
            raise AppError(422, "llm_blocked", "The AI service blocked this request.")
        candidates = data.get("candidates") or []
        if not candidates:
            raise AppError(502, "llm_empty_response", "The AI service returned no answer.")
        candidate = candidates[0]
        parts = (candidate.get("content") or {}).get("parts") or []
        text = "".join(
            p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")
        )
        reason = candidate.get("finishReason")
        if reason == "MAX_TOKENS":
            raise AppError(502, "llm_truncated", "The AI answer was cut off. Try again.")
        if reason not in (None, "STOP", "FINISH_REASON_UNSPECIFIED") and not text.strip():
            raise AppError(422, "llm_blocked", "The AI service declined to answer.")
        if not text.strip():
            raise AppError(502, "llm_empty_response", "The AI service returned an empty answer.")
        return text


def _section(prompt: str, tag: str) -> str:
    start = prompt.rfind(f"<{tag}>")
    if start < 0:
        return ""
    start += len(tag) + 2
    end = prompt.find(f"</{tag}>", start)
    return prompt[start:end].strip() if end >= 0 else ""


class MockLLMClient(LLMClient):
    """Offline stand-in for development and tests. It only rearranges the facts it
    is given, so it never invents anything."""

    name = "mock"

    def generate_json(self, system: str, prompt: str, schema: dict) -> str:
        kind = _section(prompt, "task")
        facts = json.loads(_section(prompt, "candidate_facts") or "{}")
        job = json.loads(_section(prompt, "job_posting") or "{}")
        guidance = json.loads(_section(prompt, "guidance") or "{}")
        emphasize = set(guidance.get("emphasize", []))
        skills = sorted(facts.get("skills", []), key=lambda s: (s not in emphasize, s))

        if kind == "resume":
            headline = facts.get("headline") or "Candidate"
            experience = []
            for entry in facts.get("experience", []):
                if entry.get("description"):
                    first = re.split(r"(?<=[.!?])\s+", entry["description"])[0][:250]
                    experience.append({"index": entry["index"], "bullets": [first]})
            result = {
                "summary": f"{headline} with hands-on skills in {', '.join(skills[:4])}.",
                "skills": skills, "experience": experience,
            }
        elif kind == "cover_letter":
            result = {"paragraphs": [
                f"I am writing to apply for the {job.get('title')} position at {job.get('company')}.",
                f"My background includes work with {', '.join(skills[:3])}, "
                "which I understand are relevant to this role.",
                "Thank you for considering my application. I would welcome the opportunity "
                "to discuss how I can contribute.",
            ]}
        else:
            questions = json.loads(_section(prompt, "questions") or "[]")
            result = {"answers": [
                {"index": q["index"], "needs_user_input": False,
                 "answer": f"Based on my background in {', '.join(skills[:3])}, I am well suited "
                           "to this question and happy to discuss it further."}
                for q in questions
            ]}
        return json.dumps(result)


def get_llm_client() -> LLMClient:
    if settings.gemini_backend == "mock":
        if settings.environment == "production":
            raise _not_configured("The mock AI backend cannot be used in production.")
        return MockLLMClient()
    key = settings.gemini_api_key.get_secret_value() if settings.gemini_api_key else None
    return GeminiClient(
        key, settings.gemini_model, timeout=settings.gemini_timeout_seconds,
        max_retries=settings.gemini_max_retries, structured=settings.gemini_structured_output,
        max_output_tokens=settings.gemini_max_output_tokens,
    )
