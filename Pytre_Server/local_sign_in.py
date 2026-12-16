"""
Local sign-in, server side (option --local-sign-in): the channel of Pytre_Core/local_channel.py, served in its own
thread, gives a client running on this machine a session for its own account, named by the system. A Local account
signs in this way, and so does a Basic or OIDC one named after a domain account, see _refusal_reason(): its session
then stays on this machine, see auth_token.opened_locally().
"""

import asyncio
import logging
import threading
from typing import Any

from fastapi import FastAPI

from Pytre_Core.context import UserContext
from Pytre_Core.local_channel import LocalChannelServer
from Pytre_Core.local_channel_protocol import ANSWER_TIMEOUT_SECS, SessionTokens, SignInErrorCode
from Pytre_Core.users import AuthType, User
from Pytre_Core.utils import log as _log
from Pytre_Server.audit import audit, shorten
from Pytre_Server.routes.client_auth import session_tokens
from Pytre_Server.server_state import ServerState

LOCAL_ADDRESS: str = "127.0.0.1"  # address of the sessions opened through the channel
DOMAIN_SEPARATOR: str = "\\"  # in the name the system gives a domain account: corp.example.com\alice
STOP_TIMEOUT: float = 5.0  # secs the server waits for the channel thread as it stops


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


class LocalSignIn:
    """The local sign-in channel of the server of `app`, listening on `port`. The channel thread only waits for the
    clients: each answer is computed in the event loop, as for a request (accounts, sessions, audit)."""

    def __init__(self, app: FastAPI, port: int):
        self._app: FastAPI = app
        self._channel = LocalChannelServer(port, self._answer)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Opens the channel and serves it in a thread, from the event loop at startup. Raises LocalChannelError,
        e.g. if another process already holds the channel's name: the server must not start then."""
        self._loop = asyncio.get_running_loop()
        self._channel.open()

        self._thread = threading.Thread(target=self._serve, name="local-sign-in", daemon=True)
        self._thread.start()
        log(f"Local sign-in enabled, channel '{self._channel.name}'", logging.INFO)

    async def stop(self) -> None:
        """Closes the channel and waits for its thread: to do before the sessions are closed"""
        self._channel.close()
        if self._thread is not None:
            await asyncio.to_thread(self._thread.join, STOP_TIMEOUT)

    def _serve(self) -> None:
        try:
            self._channel.serve()
        except Exception as e:  # e.g. LocalChannelFatalError: the channel stops, the server goes on
            log(f"Local sign-in stopped: {e}", logging.ERROR)

    def _answer(self, account_name: str) -> dict[str, Any]:
        """Answer to the client of `account_name`, from the channel thread"""
        if self._loop is None:
            raise RuntimeError("Local sign-in not started")

        future = asyncio.run_coroutine_threadsafe(self._sign_in(account_name), self._loop)
        try:
            return future.result(ANSWER_TIMEOUT_SECS)
        except TimeoutError:
            future.cancel()  # the client gets no answer: no session should be left for it
            raise

    async def _sign_in(self, account_name: str) -> dict[str, Any]:
        state: ServerState = self._app.state.server  # replaced as a whole by some reloads: read at each sign-in
        user = UserContext(state.app_ctx.users, username=account_name).user

        reason = _refusal_reason(user, account_name)
        if reason is not None:
            attempted = shorten(account_name)
            msg = f"Failed local sign-in for {attempted!r}: {reason}"
            audit("client.local_login.failed", LOCAL_ADDRESS, msg, target=attempted)
            return SignInErrorCode.REFUSED.to_answer(f"No account '{account_name}' can sign in locally on this server")

        session, jti = await state.resources.sessions.register_session(user.username, LOCAL_ADDRESS)
        msg = f"User {user.username!r} signed in locally"
        audit("client.local_login", LOCAL_ADDRESS, msg, actor=user.username, target=user.username)

        refresh_token, access_token = session_tokens(state, session, jti, local=True)
        return SessionTokens(refresh_token, access_token).to_answer()


def _refusal_reason(user: User, account_name: str) -> str | None:
    """Why `user`, whose account the system names `account_name`, can't sign in locally, for the logs: None if it
    can. Under a name of this machine, without a domain, only a Local account can: a Basic or OIDC account with a
    plain name, e.g. admin, would otherwise be open to anyone with an account of that name on this machine."""
    if not user.exists:
        return "unknown account"
    if user.auth_type is AuthType.NONE:
        return "disabled account"
    if user.auth_type is not AuthType.LOCAL and DOMAIN_SEPARATOR not in account_name:
        return f"{user.auth_type} account without a domain, not Local"
    return None
