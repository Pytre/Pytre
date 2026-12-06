"""
Tests for Pytre_Core/remote_http.py
"""


import pytest

from Pytre_Core.remote_http import (
    RemoteInsecureChannelError,
    detail_from_response,
    https_required_error,
)
from tests.unit.core.remotes.fakes import (
    FakeResponse,
    HTTPS_REQUIRED,
    http_answer,
)


# ================================================================================
# detail_from_response
# ================================================================================


@pytest.mark.unit
def test_detail_from_response_returns_detail_when_present():
    response = FakeResponse(json_data={"detail": "Something specific went wrong"})

    assert detail_from_response(response, "fallback") == "Something specific went wrong"


@pytest.mark.unit
def test_detail_from_response_falls_back_when_response_is_none():
    assert detail_from_response(None, "fallback") == "fallback"


@pytest.mark.unit
def test_detail_from_response_falls_back_when_detail_is_not_a_string():
    """FastAPI's own validation errors (422) put a list of error objects in "detail", not a
    plain string - must not be used as-is."""
    response = FakeResponse(json_data={"detail": [{"loc": ["body"], "msg": "field required"}]})

    assert detail_from_response(response, "fallback") == "fallback"


@pytest.mark.unit
def test_detail_from_response_falls_back_when_detail_is_empty():
    response = FakeResponse(json_data={"detail": ""})

    assert detail_from_response(response, "fallback") == "fallback"


@pytest.mark.unit
def test_detail_from_response_falls_back_when_body_has_no_detail_key():
    response = FakeResponse(json_data={"other_key": "value"})

    assert detail_from_response(response, "fallback") == "fallback"


@pytest.mark.unit
def test_detail_from_response_falls_back_when_body_is_not_a_json_object():
    """Valid JSON but not an object (e.g. the body is literally `null`) - `.get("detail")`
    would raise AttributeError, not silently return None."""
    response = FakeResponse(json_data=None)

    assert detail_from_response(response, "fallback") == "fallback"


@pytest.mark.unit
def test_detail_from_response_falls_back_when_body_is_not_json():
    class _NotJsonResponse:
        def json(self):
            raise ValueError("not json")

    assert detail_from_response(_NotJsonResponse(), "fallback") == "fallback"


# ================================================================================
# Plain HTTP refused by the remote
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "response",
    [
        http_answer(403, HTTPS_REQUIRED),
        http_answer(308, headers={"Location": "https://pytre.example.com/servers"}),
        http_answer(301, headers={"Location": "HTTPS://pytre.example.com/"}),
    ],
    ids=["refused-by-the-server", "redirected-by-a-proxy", "redirected-in-capitals"],
)
def test_https_required_error_recognizes_a_refusal_of_plain_http(response):
    error = https_required_error("alice@pytre.example.com:8000", response)

    assert isinstance(error, RemoteInsecureChannelError)
    assert str(error) == "alice@pytre.example.com:8000 requires HTTPS: its address must start with https://"


@pytest.mark.unit
@pytest.mark.parametrize(
    "response",
    [
        http_answer(403, {"detail": "Only available from the server itself"}),
        http_answer(403, text="<html>Forbidden by the proxy</html>"),
        http_answer(302, headers={"Location": "http://pytre.example.com/elsewhere"}),
        http_answer(401, HTTPS_REQUIRED),
        http_answer(500, {"detail": "Internal Server Error"}),
    ],
    ids=["other-403", "403-not-json", "redirected-to-http", "code-on-another-status", "500"],
)
def test_https_required_error_ignores_any_other_answer(response):
    assert https_required_error("alice@pytre.example.com:8000", response) is None
