"""
Address of a remote: its identity (url, port, username), its credentials and tokens, the channel allowed to it, and
its form in the remotes files.
"""

import ipaddress
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Self
from urllib.parse import urlparse
from uuid import uuid4

import httpx2
import jwt

from Pytre_Core.i18n import N_, translatable_err
from Pytre_Core.keyring import KeyringCatalog
from Pytre_Core.users import AuthType
from Pytre_Core.utils import log as _log

MANAGED_FIELDS = ("url", "port", "description", "auth_method", "allow_unsecure_channel")  # the file's, kept in sync

LOCAL_SIGN_IN_URL = "http://127.0.0.1"  # not localhost, possibly ::1 while the server listens on 127.0.0.1

REMOTES_CIPHER: KeyringCatalog = KeyringCatalog.REMOTES_ENCRYPTION_KEY

_TOKEN_MIN_REMAINING = timedelta(seconds=5)  # a token about to expire is renewed before it's sent
_CLOCK_OFFSET_WARNING = timedelta(minutes=2)  # a wider offset with a server's clock is logged when it appears


def log(msg: str | object, level: int = logging.INFO, sublogger: str = __name__) -> None:
    _log(msg, level=level, sublogger=sublogger)


@dataclass
class RemoteClock:
    """The clock of a remote's server as seen from this computer: tokens are judged by it, the server being the one
    that decides while this computer's clock may be off"""

    offset: timedelta | None = None  # server's clock minus this computer's, None until a response was read

    def now(self) -> datetime:
        """The server's time now, this computer's until an offset is known"""
        return datetime.now(UTC) + (self.offset or timedelta(0))

    def note(self, response: httpx2.Response, remote_id: str) -> None:
        """Keeps the offset read in `response`, the last one known if it has none. Logs a wide offset when it
        appears."""

        offset = self.offset_in(response)
        if offset is None:
            return

        was_wide = self.offset is not None and abs(self.offset) >= _CLOCK_OFFSET_WARNING
        self.offset = offset

        if abs(offset) >= _CLOCK_OFFSET_WARNING and not was_wide:
            minutes = abs(offset).total_seconds() / 60
            direction = "behind" if offset > timedelta(0) else "ahead of"
            msg = f"Clock of this computer is {minutes:.0f} min {direction} the one of {remote_id}"
            log(f"{msg}: tokens are judged by the server's clock", logging.WARNING)

    @staticmethod
    def offset_in(response: httpx2.Response) -> timedelta | None:
        """How far the clock of the server that sent `response` is ahead of this computer's (negative if behind),
        read in its Date header to the second. None if the header is missing or unreadable, e.g. a date without
        time zone."""
        try:
            server_now = parsedate_to_datetime(response.headers.get("date", ""))
        except TypeError, ValueError:
            return None

        if server_now.tzinfo is None:
            return None

        return server_now - datetime.now(UTC)


class RemoteAddress:
    """Handles a remote definition infos"""

    def __init__(
        self,
        url: str,
        port: int,
        username: str,
        auth_method: AuthType = AuthType.BASIC,
        password: str = "",
        uuid: str = "",
        description: str = "",
        refresh_token: str = "",
        allow_unsecure_channel: bool = False,
        managed: bool = False,
        ask_for_login: bool = True,
    ):
        self.uuid: str = uuid if uuid != "" else str(uuid4())
        self.url: str = url
        self.port: int = port
        self.username: str = username
        self.auth_method: AuthType = auth_method
        self.password: str = password
        self.description: str = description
        self.refresh_token: str = refresh_token
        self.access_token: str = ""  # in memory only, to_dict / from_dict don't use it
        self.allow_unsecure_channel = allow_unsecure_channel
        self.managed: bool = managed  # deployed by the administrator, kept in sync with it
        self.ask_for_login: bool = ask_for_login  # whether the client asks to log in when no session is available

        self._stored_refresh_token: str = ""  # as last read from or written to the remotes file by this instance
        self.clock: RemoteClock = RemoteClock()  # in memory only

    @property
    def base_id(self) -> str:
        """Base identity of a remote as url:port"""
        for val in (self.url, self.port):
            if str(val).strip() == "":
                raise translatable_err(ValueError, N_("The URL and port must be filled in"))

        return f"{self.url.strip().rstrip('/').lower()}:{self.port}"

    @property
    def id(self) -> str:
        """Return as username@url:port"""
        if self.username.strip() == "":
            raise translatable_err(ValueError, N_("The URL, port and login must be filled in"))

        return f"{self.username.strip()}@{self.base_id}".lower()

    @property
    def description_for_ui(self) -> str:
        """Return `description` if not empty else fallback to `id`"""
        return self.description or self.id

    @property
    def is_this_machine(self) -> bool:
        """Whether the address is this machine's: localhost, 127.0.0.0/8 or ::1"""
        host = urlparse(self.url).hostname or ""
        if host == "localhost":
            return True

        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:  # a host name
            return False

    def channel_is_allowed(self, allow_plain_http: bool) -> bool:
        """True if credentials and tokens may be sent to this remote: always over HTTPS, and over plain HTTP to the
        machine itself (localhost, 127.0.0.0/8, ::1). Over plain HTTP elsewhere only if `allow_plain_http`, and then
        to a private network address (RFC 1918...) or when `allow_unsecure_channel` is set."""
        parsed_url = urlparse(self.url)

        if parsed_url.scheme == "https" or self.is_this_machine:
            return True
        if not allow_plain_http:
            return False

        try:
            address = ipaddress.ip_address(parsed_url.hostname or "")
        except ValueError:
            address = None  # a host name

        return (address is not None and address.is_private) or self.allow_unsecure_channel

    def sync_with(self, wanted: RemoteAddress, is_managed: bool | None = None) -> bool:
        """Sync infos with `wanted`. Force `managed` if `is_managed` not None. Returns if there was any change."""
        changed = False

        if is_managed is not None and self.managed != is_managed:
            self.managed = is_managed
            changed = True

        if (self.url, self.port, self.auth_method) != (wanted.url, wanted.port, wanted.auth_method):
            self.refresh_token = ""
            self.access_token = ""

        for field in MANAGED_FIELDS:
            if getattr(self, field) != getattr(wanted, field):
                setattr(self, field, getattr(wanted, field))
                changed = True

        return changed

    def refresh_token_is_valid(self, min_remaining: timedelta = _TOKEN_MIN_REMAINING) -> bool:
        """Whether the refresh token exists, well-formed, and won't expire within `min_remaining`"""
        return self._token_is_valid(self.refresh_token, min_remaining)

    def access_token_is_valid(self, min_remaining: timedelta = _TOKEN_MIN_REMAINING) -> bool:
        """Whether the access token exists, well-formed, and won't expire within `min_remaining`"""
        return self._token_is_valid(self.access_token, min_remaining)

    def _token_is_valid(self, token: str, min_remaining: timedelta) -> bool:
        """Return whether the token exists, well-formed, and won't expire within `min_remaining`, by the server's
        clock once known, see RemoteClock"""
        try:
            decoded = jwt.decode(token, options={"verify_signature": False, "verify_exp": False})
        except jwt.InvalidTokenError:
            return False

        exp = decoded.get("exp")
        if not isinstance(exp, (int, float)):
            return False
        exp = datetime.fromtimestamp(exp, tz=UTC)

        return self.clock.now() < exp - (min_remaining or timedelta(seconds=5))

    def remember_stored_refresh_token(self) -> None:
        """Remembers its refresh token as the one in the remotes file, once read from or written to it"""
        self._stored_refresh_token = self.refresh_token

    def adopt_stored_refresh_token(self, stored: RemoteAddress) -> bool:
        """Takes the refresh token of `stored`, this remote as written in the remotes file now, unless this instance
        got a token of its own since it last read or wrote the file: another instance of the client may have renewed
        it there. An empty token of its own never wins over the file's. Returns whether it was taken."""

        # don't change if stored has the same token or is not the same account
        if stored.refresh_token == self.refresh_token or not self._is_same_account(stored):
            return False

        # keep token if not written yet: no other instance can have used it
        if self.refresh_token and self.refresh_token != self._stored_refresh_token:
            return False

        # otherwise use stored token
        self.refresh_token = stored.refresh_token
        self.remember_stored_refresh_token()
        return True

    def _is_same_account(self, other: RemoteAddress) -> bool:
        """Whether `other` signs in to the same account: same id and authentication method"""
        try:
            return self.id == other.id and self.auth_method is other.auth_method
        except ValueError:  # raised by self.id: url, port or username missing. No account yet
            return False

    def align_username(self) -> None:
        """If access_token contains a sub (SSO mode) then use it to align username."""
        try:
            claims = jwt.decode(self.access_token, options={"verify_signature": False})
        except jwt.InvalidTokenError:
            return

        if (sub := claims.get("sub")) and sub != self.username:
            self.username = sub

    def build_url(self, route: str = "") -> str:
        """Builds the URL to access a Remote. Returns the base URL if `route` is empty."""
        return f"{self.url}:{self.port}{route}"

    def to_dict(self) -> dict[str, str | int]:
        return {
            "uuid": self.uuid,
            "url": self.url,
            "port": self.port,
            "username": self.username,
            "auth_method": self.auth_method.value,
            "encrypted_pwd": REMOTES_CIPHER.encrypt(self.password),
            "description": self.description,
            "allow_unsecure_channel": self.allow_unsecure_channel,
            "managed": self.managed,
            "ask_for_login": self.ask_for_login,
            "token": REMOTES_CIPHER.encrypt(self.refresh_token),
        }

    @classmethod
    def from_dict(cls, dict_attr: dict[str, str | int]) -> Self:
        if not isinstance(dict_attr, dict):
            msg = f"RemoteAddress.from_dict() expected dict got {type(dict_attr).__name__}"
            log(msg, logging.ERROR)
            raise TypeError(msg)

        # determine which password key is in dict_attr
        # pwd_key will be None unless password has been encrypted
        pwd_attr_vals = {"password": None, "encrypted_pwd": "encrypted_pwd"}

        pwd_attr_found = [v for k, v in pwd_attr_vals.items() if k in dict_attr]
        if len(pwd_attr_found) > 1:
            raise ValueError("Dict to build RemoteAddress can't have both password and encrypted_pwd")

        pwd_key = pwd_attr_found[0] if pwd_attr_found else None

        # key as class attribute, value as key from dict_attr (None if no difference)
        kwargs: dict = {
            "uuid": None,
            "url": None,
            "port": None,
            "username": None,
            "auth_method": None,
            "password": pwd_key,
            "description": None,
            "allow_unsecure_channel": None,
            "managed": None,
            "ask_for_login": None,
            "refresh_token": "token",
        }

        # loop kwargs to set args for init with value from dict_attr
        for key, dict_key in kwargs.items():
            val = dict_attr.get(dict_key or key)

            # control required attributes are not None
            if val is None and key in ("url", "port", "username"):
                msg = f"{key} is required to create a RemoteAddress"
                log(msg, logging.ERROR)
                raise ValueError(msg)
            # special conversion for optional attributes
            elif key == "auth_method":
                auth_type = AuthType.from_value(str(val)) if val else None
                val = auth_type if auth_type is not None and auth_type is not AuthType.NONE else AuthType.BASIC
            elif key in ("allow_unsecure_channel", "managed"):
                val = str(val).lower() == "true" if val else False
            elif key == "ask_for_login":
                val = str(val).lower() != "false" if val not in (None, "") else True  # absent from a former file
            # convert None val for other optional attributes
            else:
                val = val or ""

            if key == "uuid" and not val:
                val = str(uuid4())  # generate an uuid if missing
            elif key in ("url", "username") and val == "":
                msg = f"{key} can't be empty to create a RemoteAddress"
                log(msg, logging.ERROR)
                raise ValueError(msg)
            elif key == "port":
                val = str(val)
                if val.isdigit() and val != "0":
                    val = int(val)
                else:
                    if val == "0":
                        error = translatable_err(ValueError, N_("The port can't be 0"))
                    else:
                        error = translatable_err(ValueError, N_("The port must be a whole number: {value}"), value=val)
                    log(error, logging.ERROR)
                    raise error
            elif key == "password":
                if pwd_key is not None:
                    val = REMOTES_CIPHER.decrypt(str(val))
            elif key == "refresh_token":
                val = REMOTES_CIPHER.decrypt(str(val))

            kwargs[key] = val

        # create the instance
        address = cls(**kwargs)

        # a local remote signs in locally, whatever address the file gives, and needs no permission for plain HTTP
        if address.auth_method is AuthType.LOCAL:
            if address.url.strip().rstrip("/").lower() != LOCAL_SIGN_IN_URL:
                msg = f"Local remote on port {address.port}: URL {address.url!r} ignored, {LOCAL_SIGN_IN_URL} used"
                log(msg, logging.WARNING)
            address.url = LOCAL_SIGN_IN_URL
            address.allow_unsecure_channel = False

        return address
