"""
Tests for Pytre_Core/local_channel_windows.py, Windows only: what the tests of local_channel.py, run with this
channel on Windows, can't reach (accounts that aren't users).
"""

import ctypes
from ctypes import wintypes

import pytest

from Pytre_Core.local_channel_protocol import LocalChannelError

windows = pytest.importorskip("Pytre_Core.local_channel_windows", reason="Windows only", exc_type=ImportError)

pytestmark = pytest.mark.unit


def sid_of(text: str) -> ctypes.Array:
    """Copy of the SID written `text`, e.g. "S-1-5-18" """
    convert = windows.advapi32.ConvertStringSidToSidW
    convert.argtypes, convert.restype = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPVOID)], wintypes.BOOL

    pointer = wintypes.LPVOID()
    assert convert(text, ctypes.byref(pointer))
    try:
        sid = ctypes.create_string_buffer(windows.advapi32.GetLengthSid(pointer))
        assert windows.advapi32.CopySid(len(sid), sid, pointer)
    finally:
        windows.kernel32.LocalFree(pointer)

    return sid


@pytest.mark.parametrize(
    "sid",
    [
        pytest.param("S-1-5-18", id="local_system"),
        pytest.param("S-1-5-32-544", id="administrators_group"),
    ],
)
def test_account_that_isnt_a_user_is_refused(sid):
    """A service or a group can't stand for a user of Pytre"""
    with pytest.raises(LocalChannelError, match="isn't a user account"):
        windows._account_name(sid_of(sid))


def test_dns_name_of_an_unknown_domain_is_refused():
    """A domain no domain controller answers for gives an error, not a name made up from the NetBIOS one"""
    with pytest.raises(LocalChannelError, match=r"DNS name of the domain 'PYTRENODOMAIN': DsGetDcNameW failed"):
        windows._dns_domain_name("PYTRENODOMAIN")
