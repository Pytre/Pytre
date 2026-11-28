"""
Tests for the routes of the executions by jobs (Pytre_Server/routes/client_jobs.py): the parts testable without a
full FastAPI TestClient round trip, the routes themselves being tested in tests/integration/routes/test_jobs.py.
"""

import pytest

from Pytre_Server.routes.client_jobs import _accepts_batch_encoding


@pytest.mark.unit
@pytest.mark.parametrize(
    "accept_encoding",
    ["gzip, deflate, zstd", "zstd", "ZSTD", " gzip ,zstd ", "zstd;q=1.0, gzip;q=0.5"],
)
def test_an_accept_encoding_announcing_zstd_accepts_the_batch_encoding(accept_encoding):
    assert _accepts_batch_encoding(accept_encoding)


@pytest.mark.unit
@pytest.mark.parametrize("accept_encoding", ["", "gzip, deflate", "identity", "xzstd", "zstd-like"])
def test_an_accept_encoding_not_announcing_zstd_refuses_the_batch_encoding(accept_encoding):
    assert not _accepts_batch_encoding(accept_encoding)
