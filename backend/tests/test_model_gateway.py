"""Model gateway: hosted OpenAI-compatible adapter behaviour and sensitivity routing (HTTP is mocked)."""
import httpx
import pytest

from app.core.exceptions import ConfigurationError, ModelProviderError
from app.intelligence import model_gateway as mg
from app.persistence.database import db_session

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["answer"],
          "properties": {"answer": {"type": "string"}}}


def _resp(status: int, content: str | None = None, error: str = "") -> httpx.Response:
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    if status >= 400:
        return httpx.Response(status, json={"error": {"message": error}}, request=req)
    return httpx.Response(200, json={"model": "m", "usage": {"prompt_tokens": 3, "completion_tokens": 2},
                                     "choices": [{"finish_reason": "stop", "message": {"content": content}}]},
                          request=req)


def _provider() -> mg.OpenAICompatProvider:
    return mg.OpenAICompatProvider("m", "https://example.invalid/v1", "k", {}, label="hosted LLM API",
                                   require_key=True)


def test_valid_output_is_returned(monkeypatch):
    monkeypatch.setattr(mg.httpx, "post", lambda *a, **k: _resp(200, '{"answer": "ok"}'))
    res = _provider().generate_structured(system="s", prompt="p", schema=SCHEMA, max_tokens=50)
    assert res.data == {"answer": "ok"} and res.input_tokens == 3


def test_output_violating_schema_is_rejected(monkeypatch):
    monkeypatch.setattr(mg.httpx, "post", lambda *a, **k: _resp(200, '{"answer": 5, "extra": 1}'))
    with pytest.raises(ModelProviderError):
        _provider().generate_structured(system="s", prompt="p", schema=SCHEMA, max_tokens=50)


def test_non_json_output_is_rejected(monkeypatch):
    monkeypatch.setattr(mg.httpx, "post", lambda *a, **k: _resp(200, "Sure! Here you go"))
    with pytest.raises(ModelProviderError):
        _provider().generate_structured(system="s", prompt="p", schema=SCHEMA, max_tokens=50)


def test_json_schema_unsupported_retries_in_json_object_mode(monkeypatch):
    sent = []

    def post(url, json, headers, timeout):  # noqa: A002
        sent.append(json["response_format"]["type"])
        return _resp(400, error="json_schema not supported") if len(sent) == 1 else _resp(200, '{"answer": "ok"}')
    monkeypatch.setattr(mg.httpx, "post", post)
    res = _provider().generate_structured(system="s", prompt="p", schema=SCHEMA, max_tokens=50)
    assert sent == ["json_schema", "json_object"] and res.data == {"answer": "ok"}


def test_rejected_key_is_a_configuration_error(monkeypatch):
    monkeypatch.setattr(mg.httpx, "post", lambda *a, **k: _resp(401, error="invalid api key"))
    with pytest.raises(ConfigurationError):
        _provider().generate_structured(system="s", prompt="p", schema=SCHEMA, max_tokens=50)


def test_hosted_profile_needs_a_key():
    with pytest.raises(ConfigurationError):
        mg.OpenAICompatProvider("m", "https://example.invalid/v1", None, {}, require_key=True)


def test_routing_prefers_hosted_and_never_sends_restricted_data(monkeypatch):
    monkeypatch.setenv("HOSTED_LLM_API_KEY", "test-key")
    with db_session() as db:
        routes, _ = mg.candidate_routes(db, "extraction", "confidential")
        assert [r.profile.name for r in routes][0] == "hosted-llm"
        routes, skipped = mg.candidate_routes(db, "answer", "restricted")
        assert "hosted-llm" not in [r.profile.name for r in routes]
        assert any(s["profile"] == "hosted-llm" and "restricted" in s["reason"] for s in skipped)


def test_failing_hosted_model_falls_back_to_rules(monkeypatch):
    monkeypatch.setenv("HOSTED_LLM_API_KEY", "test-key")
    monkeypatch.setattr(mg.httpx, "post", lambda *a, **k: _resp(500, error="upstream down"))
    with db_session() as db:
        res, info = mg.call_structured(db, purpose="intent", sensitivity="internal", system="s", prompt="p",
                                       schema=SCHEMA)
    assert res is None and info["selected"]["deterministic"] is True
    assert info["attempts"] and info["attempts"][0]["profile"] == "hosted-llm"


def test_short_rate_limit_is_waited_out_once(monkeypatch):
    calls = []

    def post(url, json, headers, timeout):  # noqa: A002
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"message": "slow down"}},
                                  request=httpx.Request("POST", url))
        return _resp(200, '{"answer": "ok"}')
    monkeypatch.setattr(mg.httpx, "post", post)
    assert _provider().generate_structured(system="s", prompt="p", schema=SCHEMA, max_tokens=50).data == {"answer": "ok"}
    assert len(calls) == 2


# ------------------------------------------------------------------ interpreter / extraction safeguards
def test_platform_decides_outcomes_not_the_model():
    from app.intelligence.interpreter import canonical_outcomes
    assert canonical_outcomes("extraction", {}, ["extracted_records"]) == ["validated_records"]
    assert canonical_outcomes("knowledge", {}, ["retrieved_passages"]) == ["grounded_answer"]
    assert canonical_outcomes("knowledge", {}, ["version_comparison"]) == ["version_comparison"]
    assert canonical_outcomes("action", {}, ["booking_confirmation"]) == ["booking_confirmation", "booking_verification"]
    assert canonical_outcomes("action", {"operation": "cancel"}, []) == ["booking_change", "booking_verification"]
    assert canonical_outcomes("mixed", {}, ["extracted_records", "policy_assessment", "booking_confirmation"]) == \
        ["validated_records", "policy_assessment", "booking_confirmation", "booking_verification"]
    assert canonical_outcomes("unsupported", {}, ["translated_text"]) == ["translated_text"]


def test_patient_requests_are_restricted():
    from app.intelligence.interpreter import request_sensitivity
    assert request_sensitivity("What is the HbA1c for patient HSS-P1001?") == "restricted"
    assert request_sensitivity("Summarise the HSS charts") == "restricted"
    assert request_sensitivity("Book a bouquet of roses") == "confidential"


def test_model_gaps_filled_from_rules_and_conflicts_flagged():
    from app.extraction.engine import combine_records, extract, get_schema, ground_llm_values
    sd = get_schema("logistics_shipment")
    text = "Customer Name: Rahul Desai\nOrigin City: Bengaluru\nPackage Type: Cartons\nGross Weight: approx 1.5 tonnes\n"
    src = {"kind": "document", "artifact_id": "a", "filename": "f.txt"}
    llm_out = {f["name"]: {"value": None, "quote": None} for f in sd.fields}
    llm_out["customer_name"] = {"value": "Rahul Desai", "quote": "Rahul Desai"}
    llm_out["origin_city"] = {"value": "Mumbai", "quote": "Bengaluru"}  # wrong value, grounded quote
    llm_out["destination_pincode"] = {"value": "560001", "quote": "560001"}  # not in text: must be discarded
    rec = combine_records(sd, ground_llm_values(sd, text, llm_out, source=src, reference_date=None),
                          extract(sd, text, source=src, reference_date=None))
    assert rec["data"]["package_type"] is not None and rec["data"]["weight_kg"] == 1500.0  # filled from rules
    assert rec["data"]["destination_pincode"] is None  # never invented
    assert "origin_city" in rec["combination"]["conflicts"] and "origin_city" in rec["uncertain_fields"]
    assert rec["method"] == "llm+rules"
