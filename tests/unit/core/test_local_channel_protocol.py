"""
Tests for Pytre_Core/local_channel_protocol.py
"""

import json

import pytest

from Pytre_Core.local_channel_protocol import (
    ANSWER_TIMEOUT_SECS,
    CLIENT_TIMEOUT_SECS,
    IO_TIMEOUT_SECS,
    MAX_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    LocalSignInError,
    LocalSignInRefusedError,
    SessionTokens,
    SignInErrorCode,
    channel_name,
    decode_message,
    encode_message,
    is_supported_request,
    sign_in_request,
)

pytestmark = pytest.mark.unit


def test_channel_name_follows_the_port():
    """One channel per server port: several servers can run on a machine"""
    assert channel_name(8000) == "Pytre_Server_8000"
    assert channel_name(8000) != channel_name(8001)


def test_client_waits_longer_than_the_server_takes_to_answer():
    """Otherwise a slow server's "server error" would come after the client gave up, as a timeout"""
    assert CLIENT_TIMEOUT_SECS >= ANSWER_TIMEOUT_SECS + IO_TIMEOUT_SECS


# ================================================================================
# Messages
# ================================================================================


def test_encode_and_decode_a_message():
    assert decode_message(encode_message({"a": 1, "b": "é"})) == {"a": 1, "b": "é"}


def test_encode_refuses_a_message_too_large():
    with pytest.raises(ValueError):
        encode_message({"text": "x" * MAX_MESSAGE_BYTES})


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"", id="empty"),
        pytest.param(b"\xff\xfe", id="not_utf8"),
        pytest.param(b"{not json", id="not_json"),
        pytest.param(b"[1, 2]", id="not_an_object"),
    ],
)
def test_decode_gives_none_for_anything_but_a_json_object(data):
    assert decode_message(data) is None


def test_sign_in_request_is_supported():
    assert is_supported_request(sign_in_request())
    assert json.loads(sign_in_request()) == {"version": PROTOCOL_VERSION}


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(json.dumps({"version": PROTOCOL_VERSION + 1}).encode(), id="other_version"),
        pytest.param(b"{}", id="no_version"),
        pytest.param(b"\xff", id="not_utf8"),
        pytest.param(b"[]", id="not_an_object"),
    ],
)
def test_other_requests_are_not_supported(data):
    assert not is_supported_request(data)


# ================================================================================
# Answers
# ================================================================================


def test_session_answer_round_trip():
    session = SessionTokens("refresh", "access")

    assert SessionTokens.from_answer(encode_message(session.to_answer())) == session


def test_refused_answer_raises_with_its_detail():
    answer = encode_message(SignInErrorCode.REFUSED.to_answer("No account 'alice'"))

    with pytest.raises(LocalSignInRefusedError, match="No account 'alice'"):
        SessionTokens.from_answer(answer)


def test_server_error_answer_raises_a_sign_in_error_but_not_a_refusal():
    answer = encode_message(SignInErrorCode.SERVER_ERROR.to_answer("Server error, see its logs"))

    with pytest.raises(LocalSignInError, match="Server error, see its logs") as raised:
        SessionTokens.from_answer(answer)
    assert not isinstance(raised.value, LocalSignInRefusedError)


def test_error_answer_without_detail_still_tells_something():
    with pytest.raises(LocalSignInRefusedError, match="refused"):
        SessionTokens.from_answer(b'{"error": "refused"}')


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b"not json", id="not_json"),
        pytest.param(b'{"refresh_token": "r"}', id="no_access_token"),
        pytest.param(b'{"refresh_token": "", "access_token": "a"}', id="empty_refresh_token"),
        pytest.param(b'{"refresh_token": 1, "access_token": "a"}', id="not_a_string"),
    ],
)
def test_invalid_answer_raises(data):
    with pytest.raises(LocalSignInError, match="Invalid answer"):
        SessionTokens.from_answer(data)
