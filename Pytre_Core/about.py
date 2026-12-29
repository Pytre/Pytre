import re
from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum, IntEnum, StrEnum
from pathlib import Path
from typing import ClassVar

from Pytre_Core.app_folders import get_images_folder, get_resources_folder
from Pytre_Core.i18n import _


class AppStage(IntEnum):
    """Release stage, from least to most stable"""

    ALPHA = 1
    BETA = 2
    RC = 3
    RELEASE = 4

    @classmethod
    def from_value(cls, value: AppStage | int | str) -> AppStage:
        """Accepts an AppStage, its number or its name (case insensitive). Raises ValueError otherwise."""
        if isinstance(value, AppStage):
            return value
        if isinstance(value, int):
            return cls(value)  # raises ValueError on an unknown number
        try:
            return cls[str(value).upper()]
        except KeyError:
            raise ValueError(f"Unknown AppStage: {value}") from None


APP_NAME: str = "Pytre"
COPYRIGHT_YEAR: str = "2021"
AUTHOR: str = "Matthieu Ferrier"
LICENSE_NAME: str = "GNU Affero General Public License"
REPO: str = "Pytre/Pytre"
HOMEPAGE_LINK: str = f"https://github.com/{REPO}"

APP_VERSION: tuple[int, int, int] = (2, 0, 0)  # major, minor, patch numbers
APP_STAGE: AppStage = AppStage.RC  # build flagged as pre-release when different from RELEASE
APP_STAGE_NUMBER: int = 4  # 0 when the stage has no number or for RELEASE

# release asset names: <basename>_<version>.exe
CLIENT_BASENAME: str = "Pytre_Client"
SERVER_BASENAME: str = "Pytre_Server"


@dataclass(frozen=True, order=True)
class AppVersion:
    """Version split into comparable parts. Ordered by version numbers, then stage, then stage number."""

    version: tuple[int, int, int]
    stage: AppStage = AppStage.RELEASE
    stage_number: int = 0

    # "2.0.0", "2.0.0-alpha", "2.0.0-beta.2" and git tags "v.2.0.0-beta.2"
    _PATTERN: ClassVar[re.Pattern[str]] = re.compile(
        r"^(?:v\.)?"
        r"(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
        r"(?:-(?P<stage>[A-Za-z]+)(?:\.(?P<stage_number>\d+))?)?$"
    )

    def __str__(self) -> str:
        if self.stage is AppStage.RELEASE:
            return self.base_version
        return f"{self.base_version}-{self.stage.name.lower()}" + (
            f".{self.stage_number}" if self.stage_number else ""
        )

    @property
    def base_version(self) -> str:
        """Version numbers only, e.g. '2.0.0'"""
        return ".".join(str(d) for d in self.version)

    @property
    def binary_version(self) -> tuple[int, int, int, int]:
        return *self.version, self.stage * 100 + self.stage_number

    @property
    def is_prerelease(self) -> bool:
        return self.stage is not AppStage.RELEASE

    @classmethod
    def build_from_string(cls, text: str) -> AppVersion:
        """Parses app version or a git tag (starting with 'v.'). Raises ValueError on unknown format or stage."""
        match = cls._PATTERN.match(text.strip())
        if not match:
            raise ValueError(f"Invalid version format: {text!r}")

        stage = AppStage.from_value(match["stage"] or AppStage.RELEASE)

        return cls(
            version=(int(match["major"]), int(match["minor"]), int(match["patch"])),
            stage=stage,
            stage_number=int(match["stage_number"]) if match["stage_number"] else 0,
        )

    @classmethod
    def current(cls) -> AppVersion:
        return cls(version=APP_VERSION, stage=APP_STAGE, stage_number=APP_STAGE_NUMBER)


def get_license_text() -> str:
    try:
        return (get_resources_folder() / "about_license.txt").read_text(encoding="utf-8")
    except OSError as e:
        return _("Error, license unavailable: {error}").format(error=e)


def full_version() -> str:
    """Version with its status if any. No spaces allowed. e.g. '2.0.0-beta.1'"""
    return str(AppVersion.current())


def expected_git_tag() -> str:
    """Git tag expected for the current version, checked by the GitHub build workflow"""
    return f"v.{full_version()}"


# ------------------------------------------------------------------------------------------
# Image of the app, a seasonal one during some periods of the year
# ------------------------------------------------------------------------------------------
class Season(StrEnum):
    """Periods of the year the app shows a seasonal image instead of its usual one, the value naming its file"""

    CHRISTMAS = "christmas"  # December 20th to 31st
    EASTER = "easter"  # Holy Week: the Monday before Easter to Easter Monday
    HALLOWEEN = "halloween"  # October 25th to November 1st
    APRIL_FOOL = "april_fool"  # April 1st
    VALENTINE = "valentine"  # February 14th

    @classmethod
    def of(cls, day: date) -> Season | None:
        """Season of `day`, None out of every season"""
        easter = cls.easter_sunday(day.year)

        if (day.month, day.day) == (4, 1):
            return cls.APRIL_FOOL
        if (day.month, day.day) == (2, 14):
            return cls.VALENTINE
        if (day.month, day.day) >= (12, 20):
            return cls.CHRISTMAS
        if (10, 25) <= (day.month, day.day) <= (11, 1):
            return cls.HALLOWEEN
        if easter - timedelta(days=6) <= day <= easter + timedelta(days=1):
            return cls.EASTER

        return None

    @staticmethod
    def easter_sunday(year: int) -> date:
        """Easter Sunday of `year` in the Gregorian calendar, by the anonymous Gregorian algorithm"""
        a = year % 19
        b, c = divmod(year, 100)
        d, e = divmod(b, 4)
        f = (b + 8) // 25
        g = (b - f + 1) // 3
        h = (19 * a + b - d - g + 15) % 30
        i, k = divmod(c, 4)
        weekday_shift = (32 + 2 * e + 2 * i - h - k) % 7
        m = (a + 11 * h + 22 * weekday_shift) // 451
        month, day = divmod(h + weekday_shift - 7 * m + 114, 31)
        return date(year, month, day + 1)


class AppImage(Enum):
    """Images of the app: their name ends with the season of the day they're shown on, if a seasonal one exists"""

    ICON = ("", ".ico")  # every size of the title bar and taskbar, for Windows
    SMALL = ("_64", ".png")  # 64 px
    FULL = ("", ".png")  # 512 px

    def __init__(self, size_suffix: str, extension: str) -> None:
        self.size_suffix: str = size_suffix
        self.extension: str = extension

    def file(self, day: date | None = None) -> Path:
        """The seasonal image of the season of `day` (today by default), the usual one out of every season or if the
        seasonal one is missing"""
        images = get_images_folder()

        season = Season.of(day or date.today())
        if season is not None and (seasonal := images / f"app_{season}{self.size_suffix}{self.extension}").exists():
            return seasonal

        return images / f"app{self.size_suffix}{self.extension}"
