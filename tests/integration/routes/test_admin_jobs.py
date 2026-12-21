"""
Integration tests for the /admin/jobs routes (Pytre_Server/routes/admin_jobs.py): the Running Jobs page of the web
administration, and the stop of a job by an admin.

The TestClient is used as a context manager: its event loop then lives for the whole test, as the server's does, so
a job started in it goes on running between two requests. The job's driver is faked: its query never ends.
"""

import asyncio
import contextlib
import json
import logging
import re
import shutil
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager
from datetime import UTC, datetime
from typing import cast

import pytest
from fastapi.testclient import TestClient

import Pytre_Core.kee as kee_module
from Pytre_Core.logs_central import ExecutionLogEntry
from Pytre_Core.sql_query.query_drivers_server import AsyncSqlDriver
from Pytre_Server.app import create_app
from Pytre_Server.jobs import ENDED_KEEP_SECS, Job, JobEnd, JobRegistry, JobStopped
from Pytre_Server.routes import admin_jobs
from tests.conftest import audit_fields, audit_records
from tests.integration.conftest import (
    TEST_BASE_URL,
    TEST_DB_PASSWORD,
    TEST_DB_PATH,
    TEST_QUERY_ID,
    TEST_SERVER_ID,
    TEST_USERNAME,
)
from tests.resources.build_test_keepass import TEST_USER_PASSWORD

pytestmark = pytest.mark.integration


@pytest.fixture
def jobs_admin_client(monkeypatch, tmp_path):
    """Signed in as the test admin, its event loop living for the whole test"""
    db_copy = tmp_path / "Pytre_test.db"
    shutil.copy(TEST_DB_PATH, db_copy)
    monkeypatch.setattr(kee_module, "KEE_FILE", db_copy)
    with TestClient(create_app(master_key=TEST_DB_PASSWORD), base_url=TEST_BASE_URL) as client:
        client.post("/admin/login", data={"username": TEST_USERNAME, "password": TEST_USER_PASSWORD})
        yield client


class _NeverEndingDriver:
    async def execute(self, _template: str, _params: dict):
        await asyncio.Event().wait()  # until the job is closed


@contextlib.asynccontextmanager
async def _use_driver() -> AsyncGenerator[_NeverEndingDriver]:
    yield _NeverEndingDriver()


def _registry(client: TestClient) -> JobRegistry:
    return client.app.state.server.resources.jobs  # type: ignore  # the app built by create_app()


def _start_job(client: TestClient, username: str = TEST_USERNAME, parameters: dict[str, str] | None = None) -> Job:
    """A job of `username` whose query runs until it's stopped, started in the server's event loop"""

    async def start() -> Job:
        semaphore = asyncio.Semaphore(1)
        await semaphore.acquire()
        log_entry = ExecutionLogEntry(
            server_id=TEST_SERVER_ID,
            user_id=username,
            user_display_name="",
            query_id=TEST_QUERY_ID,
            start=datetime.now(UTC),
            parameters=parameters or {},
        )
        driver = cast(AbstractAsyncContextManager[AsyncSqlDriver], _use_driver())
        return _registry(client).create(log_entry, 10, None, driver, "SELECT 1", {}, semaphore, "10.0.0.1")

    assert client.portal is not None  # the TestClient used as a context manager
    return client.portal.call(start)


def _page_state(client: TestClient) -> dict:
    """The state the page and its stream show, read in the server's event loop"""
    assert client.portal is not None
    return client.portal.call(lambda: admin_jobs._page_state(client.app.state.server))  # type: ignore


def _wait_listed_as_ended(client: TestClient) -> dict:
    """The page state once a stopped job finished closing"""
    for _ in range(50):
        page_state = _page_state(client)
        if page_state["ended"]:
            return page_state
        client.portal.call(asyncio.sleep, 0.02)  # type: ignore  # closed in the background
    pytest.fail("the stopped job was never listed as ended")


def _cells_text(html: str) -> list[str]:
    """Text of the <th> of `html`, tags removed"""
    return [re.sub(r"<[^>]+>", "", cell).strip() for cell in re.findall(r"<th[^>]*>(.*?)</th>", html, re.DOTALL)]


def _included_state(page: str) -> dict:
    """The state the page includes for its script"""
    match = re.search(r'<script type="application/json" id="jobs-state">(.*?)</script>', page, re.DOTALL)
    assert match is not None, "no state in the page"
    return json.loads(match.group(1))


# ================================================================================
# Access and menu
# ================================================================================


@pytest.mark.parametrize(
    "method, path", [("get", "/admin/jobs"), ("get", "/admin/jobs/stream"), ("post", "/admin/jobs/stop")]
)
def test_the_jobs_routes_require_an_admin_session(client, method, path):
    response = getattr(client, method)(path, follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("/admin/login")


def test_the_jobs_page_is_in_the_menu(admin_client):
    page = admin_client.get("/admin/users").text

    assert 'href="/admin/jobs">Running Jobs</a>' in page


def test_the_jobs_page_is_on_the_home_page(admin_client):
    page = admin_client.get("/admin").text

    assert '<a class="tool" href="/admin/jobs"><div class="tool-name">Running Jobs</div></a>' in page


# ================================================================================
# State of the page
# ================================================================================


def test_the_page_state_lists_a_running_job(jobs_admin_client):
    job = _start_job(jobs_admin_client)

    page_state = _page_state(jobs_admin_client)

    [running] = page_state["running"]
    assert (running["id"], running["username"], running["client_ip"]) == (job.id, TEST_USERNAME, "10.0.0.1")
    assert (running["query_id"], running["server_id"], running["status"]) == (TEST_QUERY_ID, TEST_SERVER_ID, "running")
    assert page_state["ended"] == []


def test_the_jobs_page_shows_its_columns_then_the_running_and_ended_sections(admin_client):
    response = admin_client.get("/admin/jobs")

    assert response.status_code == 200
    [head] = re.findall(r"<thead>(.*?)</thead>", response.text, re.DOTALL)
    assert _cells_text(head) == [
        "User Id",
        "Display name",
        "Job",
        "Server",
        "Query",
        "Started",
        "Duration",
        "State",
        "Rows",
        "Address",
        "Stop",
    ]
    separators = "".join(re.findall(r'<tbody class="jobs-separator">(.*?)</tbody>', response.text, re.DOTALL))
    assert _cells_text(separators) == ["Running", f"Ended in the last {ENDED_KEEP_SECS // 60} minutes"]


def test_the_jobs_page_includes_its_state_for_its_script(jobs_admin_client):
    """The script shows it at once, then the stream keeps it up to date"""
    job = _start_job(jobs_admin_client)

    page = jobs_admin_client.get("/admin/jobs").text

    state = _included_state(page)
    assert [running["id"] for running in state["running"]] == [job.id]
    assert TEST_SERVER_ID in [slots["server_id"] for slots in state["servers"]]  # every server, busy or not
    [server_now] = re.findall(r'data-server-now="([^"]+)"', page)
    assert abs((datetime.fromisoformat(server_now) - datetime.now(UTC)).total_seconds()) < 60  # to count durations


def test_a_parameter_cant_end_the_state_included_in_the_page(jobs_admin_client):
    """A user's value closing the script would let the rest of it run as the admin's page"""
    value = "</script><script>alert(1)</script>"
    _start_job(jobs_admin_client, parameters={"@p": value})

    page = jobs_admin_client.get("/admin/jobs").text

    assert value not in page
    [running] = _included_state(page)["running"]
    assert running["parameters"] == {"@p": value}


# ================================================================================
# Stop
# ================================================================================


def test_an_admin_stops_a_job_of_any_user(jobs_admin_client, caplog):
    client = jobs_admin_client
    job = _start_job(client, username="bob")

    with caplog.at_level(logging.INFO):
        response = client.post("/admin/jobs/stop", data={"job_id": job.id})

    assert response.status_code == 204
    with pytest.raises(JobStopped):  # its client told so
        client.portal.call(_registry(client).get, job.id, "bob")
    [ended] = _wait_listed_as_ended(client)["ended"]
    assert (ended["id"], ended["end"], ended["error"]) == (job.id, JobEnd.STOPPED, "Stopped by an administrator")

    [record] = audit_records(caplog, "job.stop")
    assert (audit_fields(record)["actor"], audit_fields(record)["target"]) == (TEST_USERNAME, "bob")
    expected = f"Job {job.short_id} of 'bob', query '{TEST_QUERY_ID}' on '{TEST_SERVER_ID}', stopped by admin"
    assert record.getMessage().startswith(f"{expected} '{TEST_USERNAME}'")


@pytest.mark.parametrize("stopped_before", [False, True], ids=["unknown", "already_stopped"])
def test_stopping_a_job_not_in_progress_is_not_found(jobs_admin_client, caplog, stopped_before):
    """E.g. ended between the display of the page and the click"""
    client = jobs_admin_client
    job_id = "unknown"
    if stopped_before:
        job_id = _start_job(client).id
        assert client.post("/admin/jobs/stop", data={"job_id": job_id}).status_code == 204
        caplog.clear()  # the audit of that first stop

    with caplog.at_level(logging.INFO):
        response = client.post("/admin/jobs/stop", data={"job_id": job_id})

    assert (response.status_code, response.json()) == (404, {"detail": "Job already ended"})
    assert audit_records(caplog, "job.stop") == []


def test_stopping_a_job_requires_its_id(jobs_admin_client):
    assert jobs_admin_client.post("/admin/jobs/stop", data={}).status_code == 422
