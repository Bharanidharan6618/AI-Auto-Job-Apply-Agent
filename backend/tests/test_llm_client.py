import json

import httpx
import pytest

from app.core.exceptions import AppError
from app.tools.llm_client import GeminiClient, MockLLMClient, _section

OK = {"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}, "finishReason": "STOP"}]}
SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}}


def client(handler, **kwargs):
    kwargs.setdefault("backoff", 0)
    return GeminiClient("secret-key-123", "gemini-3.5-flash-lite",
                        transport=httpx.MockTransport(handler), **kwargs)


def error_body(code, status, details=None):
    return {"error": {"code": code, "status": status, "message": "x", "details": details or []}}


def test_success_sends_key_in_header_and_schema_in_body():
    seen = {}

    def handler(request):
        seen["url"], seen["headers"], seen["body"] = str(request.url), request.headers, json.loads(request.content)
        return httpx.Response(200, json=OK)

    assert client(handler).generate_json("sys", "prompt", SCHEMA) == '{"a": 1}'
    assert "secret-key-123" not in seen["url"]
    assert seen["headers"]["x-goog-api-key"] == "secret-key-123"
    assert seen["url"].endswith("/models/gemini-3.5-flash-lite:generateContent")
    fmt = seen["body"]["generationConfig"]["responseFormat"]["text"]
    assert fmt["mimeType"] == "APPLICATION_JSON" and fmt["schema"] == SCHEMA
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "sys"


def test_structured_output_can_be_switched_off():
    def handler(request):
        assert "responseFormat" not in json.loads(request.content)["generationConfig"]
        return httpx.Response(200, json=OK)

    client(handler, structured=False).generate_json("s", "p", SCHEMA)


def test_thought_parts_are_ignored():
    data = {"candidates": [{"content": {"parts": [{"text": "thinking...", "thought": True},
                                                  {"text": "{}"}]}, "finishReason": "STOP"}]}
    assert client(lambda r: httpx.Response(200, json=data)).generate_json("s", "p", SCHEMA) == "{}"


def test_quota_exhausted_gives_clean_error_with_retry_hint_and_no_retry():
    calls = []

    def handler(request):
        calls.append(1)
        details = [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "22s"}]
        return httpx.Response(429, json=error_body(429, "RESOURCE_EXHAUSTED", details))

    with pytest.raises(AppError) as error:
        client(handler).generate_json("s", "p", SCHEMA)
    assert error.value.status_code == 429 and error.value.code == "llm_quota_exceeded"
    assert "22s" in error.value.message and len(calls) == 1


def test_invalid_key_comes_back_as_400_and_is_recognised():
    details = [{"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}]
    with pytest.raises(AppError) as error:
        client(lambda r: httpx.Response(400, json=error_body(400, "INVALID_ARGUMENT", details))
               ).generate_json("s", "p", SCHEMA)
    assert error.value.code == "llm_access_denied"
    assert "secret-key-123" not in error.value.message


@pytest.mark.parametrize("code,status,expected", [
    (403, "PERMISSION_DENIED", "llm_access_denied"),
    (402, "RESOURCE_EXHAUSTED", "llm_billing"),
    (404, "NOT_FOUND", "llm_model_not_found"),
    (400, "FAILED_PRECONDITION", "llm_region"),
    (400, "INVALID_ARGUMENT", "llm_bad_request"),
])
def test_error_codes_are_mapped(code, status, expected):
    with pytest.raises(AppError) as error:
        client(lambda r: httpx.Response(code, json=error_body(code, status))).generate_json("s", "p", SCHEMA)
    assert error.value.code == expected


def test_server_errors_are_retried_then_reported():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503, json=error_body(503, "UNAVAILABLE"))

    with pytest.raises(AppError) as error:
        client(handler).generate_json("s", "p", SCHEMA)
    assert error.value.code == "llm_unavailable" and len(calls) == 3


def test_temporary_error_then_success():
    replies = iter([httpx.Response(503, json=error_body(503, "UNAVAILABLE")), httpx.Response(200, json=OK)])
    assert client(lambda r: next(replies)).generate_json("s", "p", SCHEMA) == '{"a": 1}'


def test_timeout_is_reported():
    def handler(request):
        raise httpx.ReadTimeout("slow")

    with pytest.raises(AppError) as error:
        client(handler).generate_json("s", "p", SCHEMA)
    assert error.value.status_code == 504 and error.value.code == "llm_timeout"


def test_network_failure_is_reported():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(AppError) as error:
        client(handler).generate_json("s", "p", SCHEMA)
    assert error.value.code == "llm_unreachable"


@pytest.mark.parametrize("data,expected", [
    ({"promptFeedback": {"blockReason": "SAFETY"}}, "llm_blocked"),
    ({"candidates": []}, "llm_empty_response"),
    ({"candidates": [{"content": {"parts": [{"text": "{"}]}, "finishReason": "MAX_TOKENS"}]}, "llm_truncated"),
    ({"candidates": [{"finishReason": "SAFETY"}]}, "llm_blocked"),
    ({"candidates": [{"content": {"parts": [{"text": "  "}]}, "finishReason": "STOP"}]}, "llm_empty_response"),
])
def test_unusable_replies(data, expected):
    with pytest.raises(AppError) as error:
        client(lambda r: httpx.Response(200, json=data)).generate_json("s", "p", SCHEMA)
    assert error.value.code == expected


@pytest.mark.parametrize("key,model", [(None, "gemini-3.5-flash-lite"), ("replace-later", "gemini-3.5-flash-lite"),
                                       ("k" * 20, None), ("k" * 20, "bad/model?x=1")])
def test_bad_configuration_is_rejected_before_any_request(key, model):
    with pytest.raises(AppError) as error:
        GeminiClient(key, model)
    assert error.value.code == "llm_not_configured"


def test_mock_client_returns_valid_json_from_the_prompt():
    prompt = ('<task>cover_letter</task><candidate_facts>{"skills": ["python"]}</candidate_facts>'
              '<job_posting>{"title": "AI Engineer", "company": "Acme"}</job_posting><guidance>{}</guidance>')
    result = json.loads(MockLLMClient().generate_json("s", prompt, {}))
    assert "AI Engineer" in result["paragraphs"][0] and _section(prompt, "task") == "cover_letter"