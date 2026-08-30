"""
Verifies parse_structured() (libs/llm_gateway/client.py) actually catches
malformed-but-valid-JSON responses that parse_json_response() alone would
have let straight through, which was the entire point of adding it.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ.setdefault("DATABASE_URL", "postgresql+psycopg://x:x@localhost/x")
os.environ.setdefault("HF_TOKEN", "test-dummy-token")

from pydantic import ValidationError  # noqa: E402
from devsquad.libs.llm_gateway.client import parse_json_response, parse_structured  # noqa: E402
from devsquad.libs.llm_gateway.schemas import CodeSchema, ReviewSchema, PlanSchema  # noqa: E402


def test_valid_code_response_passes_both():
    text = '{"filename": "a.py", "code": "print(1)"}'
    assert parse_json_response(text) == {"filename": "a.py", "code": "print(1)"}
    result = parse_structured(text, CodeSchema)
    assert result.filename == "a.py" and result.code == "print(1)"


def test_wrong_type_passes_json_parse_but_fails_schema():
    # filename is an int, code is null — valid JSON, wrong shape.
    # This is exactly the case the old code's `"filename" not in parsed` check would have missed.
    text = '{"filename": 123, "code": null}'
    parsed = parse_json_response(text)  # succeeds — it IS valid JSON
    assert parsed == {"filename": 123, "code": None}
    try:
        parse_structured(text, CodeSchema)
        assert False, "expected ValidationError"
    except ValidationError:
        pass  # correctly caught
    except ValueError:
        pass  # ValidationError is also a ValueError — either catch path is fine


def test_missing_required_field_raises():
    text = '{"filename": "a.py"}'  # missing "code" entirely
    try:
        parse_structured(text, CodeSchema)
        assert False, "expected ValidationError"
    except ValueError:
        pass


def test_review_schema_defaults_when_keys_absent():
    text = '{}'
    result = parse_structured(text, ReviewSchema)
    assert result.approved is False
    assert result.issues == []


def test_plan_schema_validates_bare_array():
    text = '[{"id": "t1", "description": "do the thing", "depends_on": []}]'
    result = parse_structured(text, PlanSchema)
    assert len(result) == 1
    assert result[0].description == "do the thing"


def test_plan_schema_rejects_non_list():
    text = '{"not": "a list"}'
    try:
        parse_structured(text, PlanSchema)
        assert False, "expected ValidationError"
    except ValueError:
        pass


if __name__ == "__main__":
    test_valid_code_response_passes_both()
    print("PASS: valid_code_response_passes_both")
    test_wrong_type_passes_json_parse_but_fails_schema()
    print("PASS: wrong_type_passes_json_parse_but_fails_schema")
    test_missing_required_field_raises()
    print("PASS: missing_required_field_raises")
    test_review_schema_defaults_when_keys_absent()
    print("PASS: review_schema_defaults_when_keys_absent")
    test_plan_schema_validates_bare_array()
    print("PASS: plan_schema_validates_bare_array")
    test_plan_schema_rejects_non_list()
    print("PASS: plan_schema_rejects_non_list")
    print("\nparse_structured() catches real errors parse_json_response() alone would miss.")
