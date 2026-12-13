"""
Tests for Pytre_Core/about.py - AppVersion parsing, formatting and ordering
"""

import dataclasses
import struct
from datetime import date
from itertools import pairwise
from pathlib import Path

import pytest

from Pytre_Core import about
from Pytre_Core.about import AppImage, AppStage, AppVersion, Season, expected_git_tag, full_version

# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture
def current_version(monkeypatch):
    """Sets the current version constants of about.py for the duration of a test"""

    def set_current(version: tuple[int, int, int], stage: AppStage, stage_number: int = 0):
        monkeypatch.setattr(about, "APP_VERSION", version)
        monkeypatch.setattr(about, "APP_STAGE", stage)
        monkeypatch.setattr(about, "APP_STAGE_NUMBER", stage_number)

    return set_current


# ================================================================================
# Parsing
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "text, expected",
    [
        ("2.0.0", AppVersion((2, 0, 0), AppStage.RELEASE, 0)),
        ("2.0.0-alpha", AppVersion((2, 0, 0), AppStage.ALPHA, 0)),
        ("2.0.0-beta.2", AppVersion((2, 0, 0), AppStage.BETA, 2)),
        ("2.0.10-rc.1", AppVersion((2, 0, 10), AppStage.RC, 1)),
        ("v.2.0.0-beta.2", AppVersion((2, 0, 0), AppStage.BETA, 2)),
        ("v.2.0.0", AppVersion((2, 0, 0), AppStage.RELEASE, 0)),
        ("2.0.0-BETA.2", AppVersion((2, 0, 0), AppStage.BETA, 2)),
        ("  2.0.0-rc.1  ", AppVersion((2, 0, 0), AppStage.RC, 1)),
    ],
)
def test_build_from_string_parses_versions_and_git_tags(text, expected):
    assert AppVersion.build_from_string(text) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    ["", "2.0", "2.0.0.1", "v2.0.0", "2.0.0_beta.2", "2.0.0-beta.", "2.0.0-beta-2", "a.b.c", "2.0.0 beta 2"],
)
def test_build_from_string_rejects_invalid_formats(text):
    with pytest.raises(ValueError, match="Invalid version format"):
        AppVersion.build_from_string(text)


@pytest.mark.unit
def test_build_from_string_rejects_unknown_stage():
    with pytest.raises(ValueError, match="Unknown AppStage"):
        AppVersion.build_from_string("2.0.0-gamma.1")


# ================================================================================
# AppStage
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "value, expected",
    [
        (AppStage.BETA, AppStage.BETA),
        ("RC", AppStage.RC),
        ("beta", AppStage.BETA),
        ("Release", AppStage.RELEASE),
        (1, AppStage.ALPHA),
        (4, AppStage.RELEASE),
    ],
)
def test_app_stage_from_value_accepts_a_stage_its_name_or_its_number(value, expected):
    assert AppStage.from_value(value) is expected


@pytest.mark.unit
@pytest.mark.parametrize("value", ["gamma", "", 0, 5, None, 2.0])
def test_app_stage_from_value_rejects_unknown_values(value):
    with pytest.raises(ValueError):
        AppStage.from_value(value)


@pytest.mark.unit
def test_app_stages_are_ordered_from_least_to_most_stable():
    assert AppStage.ALPHA < AppStage.BETA < AppStage.RC < AppStage.RELEASE


# ================================================================================
# Formatting
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "version, expected",
    [
        (AppVersion((2, 0, 0)), "2.0.0"),
        (AppVersion((2, 0, 0), AppStage.ALPHA), "2.0.0-alpha"),
        (AppVersion((2, 0, 0), AppStage.BETA, 2), "2.0.0-beta.2"),
        (AppVersion((1, 10, 3), AppStage.RC, 1), "1.10.3-rc.1"),
    ],
)
def test_str_formats_the_version(version, expected):
    assert str(version) == expected


@pytest.mark.unit
def test_str_ignores_the_stage_number_of_a_release():
    assert str(AppVersion((2, 0, 0), AppStage.RELEASE, 3)) == "2.0.0"


@pytest.mark.unit
@pytest.mark.parametrize("text", ["2.0.0", "2.0.0-alpha", "2.0.0-beta.2", "2.0.10-rc.1"])
def test_str_and_build_from_string_round_trip(text):
    assert str(AppVersion.build_from_string(text)) == text


@pytest.mark.unit
def test_base_version_keeps_only_the_numbers():
    assert AppVersion((2, 0, 10), AppStage.BETA, 2).base_version == "2.0.10"


# ================================================================================
# Ordering
# ================================================================================


@pytest.mark.unit
def test_versions_are_ordered_by_numbers_then_stage_then_stage_number():
    ordered = [
        "1.9.9",
        "2.0.0-alpha",
        "2.0.0-alpha.1",
        "2.0.0-beta.2",
        "2.0.0-beta.10",
        "2.0.0-rc.1",
        "2.0.0",
        "2.0.1-alpha",
        "2.0.10",
        "10.0.0",
    ]
    versions = [AppVersion.build_from_string(text) for text in ordered]

    assert sorted(versions) == versions
    assert all(earlier < later for earlier, later in pairwise(versions))


@pytest.mark.unit
def test_release_is_newer_than_its_prereleases():
    release = AppVersion.build_from_string("2.0.0")

    assert release > AppVersion.build_from_string("2.0.0-rc.9")
    assert release >= AppVersion.build_from_string("2.0.0")
    assert max([release, AppVersion.build_from_string("2.0.0-beta.2")]) == release


@pytest.mark.unit
def test_tag_and_version_strings_give_equal_and_hashable_versions():
    from_tag = AppVersion.build_from_string("v.2.0.0-beta.2")
    from_version = AppVersion.build_from_string("2.0.0-beta.2")

    assert from_tag == from_version
    assert len({from_tag, from_version}) == 1


@pytest.mark.unit
def test_app_version_is_immutable():
    version = AppVersion((2, 0, 0))

    with pytest.raises(dataclasses.FrozenInstanceError):
        setattr(version, "stage", AppStage.BETA)


# ================================================================================
# Properties
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "text, expected",
    [
        ("2.0.0-alpha", (2, 0, 0, 100)),
        ("2.0.0-alpha.3", (2, 0, 0, 103)),
        ("2.0.0-beta.2", (2, 0, 0, 202)),
        ("2.0.0-rc.1", (2, 0, 0, 301)),
        ("2.0.0", (2, 0, 0, 400)),
    ],
)
def test_binary_version_encodes_the_stage_in_the_fourth_number(text, expected):
    assert AppVersion.build_from_string(text).binary_version == expected


@pytest.mark.unit
def test_binary_versions_follow_the_version_order():
    texts = ["2.0.0-alpha", "2.0.0-beta.2", "2.0.0-beta.10", "2.0.0-rc.1", "2.0.0"]
    binary_versions = [AppVersion.build_from_string(text).binary_version for text in texts]

    assert binary_versions == sorted(binary_versions)


@pytest.mark.unit
@pytest.mark.parametrize(
    "stage, expected",
    [(AppStage.ALPHA, True), (AppStage.BETA, True), (AppStage.RC, True), (AppStage.RELEASE, False)],
)
def test_is_prerelease_for_every_stage_but_release(stage, expected):
    assert AppVersion((2, 0, 0), stage).is_prerelease is expected


# ================================================================================
# Current version
# ================================================================================


@pytest.mark.unit
def test_current_is_built_from_the_module_constants(current_version):
    current_version((3, 1, 4), AppStage.RC, 2)

    assert AppVersion.current() == AppVersion((3, 1, 4), AppStage.RC, 2)


@pytest.mark.unit
def test_current_constants_form_a_valid_version():
    """Guards the values committed in about.py: the release workflow parses them back from the git tag"""
    assert AppVersion.build_from_string(expected_git_tag()) == AppVersion.current()


@pytest.mark.unit
@pytest.mark.parametrize(
    "version, stage, stage_number, expected_version, expected_tag",
    [
        ((2, 0, 0), AppStage.BETA, 2, "2.0.0-beta.2", "v.2.0.0-beta.2"),
        ((2, 0, 0), AppStage.ALPHA, 0, "2.0.0-alpha", "v.2.0.0-alpha"),
        ((2, 1, 0), AppStage.RELEASE, 0, "2.1.0", "v.2.1.0"),
    ],
)
def test_full_version_and_expected_git_tag(
    current_version, version, stage, stage_number, expected_version, expected_tag
):
    current_version(version, stage, stage_number)

    assert full_version() == expected_version
    assert expected_git_tag() == expected_tag


# ================================================================================
# Image of the app
# ================================================================================


@pytest.mark.unit
@pytest.mark.parametrize(
    "year, expected",
    [
        (2019, date(2019, 4, 21)),
        (2024, date(2024, 3, 31)),
        (2025, date(2025, 4, 20)),
        (2026, date(2026, 4, 5)),
        (2027, date(2027, 3, 28)),
        (2038, date(2038, 4, 25)),  # the latest possible date
        (2285, date(2285, 3, 22)),  # the earliest possible date
    ],
)
def test_easter_sunday(year, expected):
    assert Season.easter_sunday(year) == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "day, expected",
    [
        (date(2026, 12, 19), None),
        (date(2026, 12, 20), Season.CHRISTMAS),
        (date(2026, 12, 31), Season.CHRISTMAS),
        (date(2027, 1, 1), None),
        (date(2026, 10, 24), None),
        (date(2026, 10, 25), Season.HALLOWEEN),
        (date(2026, 11, 1), Season.HALLOWEEN),
        (date(2026, 11, 2), None),
        (date(2026, 3, 29), None),  # Easter 2026 is April 5th: its Holy Week starts on March 30th
        (date(2026, 3, 30), Season.EASTER),
        (date(2026, 4, 5), Season.EASTER),
        (date(2026, 4, 6), Season.EASTER),  # Easter Monday
        (date(2026, 4, 7), None),
        (date(2026, 7, 14), None),
    ],
)
def test_season_of_a_day(day, expected):
    assert Season.of(day) == expected


@pytest.mark.unit
@pytest.mark.parametrize("image", list(AppImage))
def test_every_season_has_its_images(image):
    """The images are looked for by the season's value: a missing one would silently show the usual image"""
    for season in Season:
        assert (about.get_resources_folder() / f"app_{season}{image.size_suffix}{image.extension}").is_file()


_ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 256]  # every size Windows shows an icon at, see tools/build_ico.py


def _ico_files() -> list[Path]:
    resources = about.get_resources_folder()
    return [resources / f"app{AppImage.ICON.extension}"] + [
        resources / f"app_{season}{AppImage.ICON.extension}" for season in Season
    ]


@pytest.mark.unit
@pytest.mark.parametrize("ico_file", _ico_files(), ids=lambda path: path.name)
def test_every_icon_is_a_standard_one(ico_file):
    """BMP images up to 64 px, a PNG one for 256 px only, as Windows expects: Tk reads only the BMP images of an
    .ico (a 16 px image stretched in the taskbar otherwise), and so do the tools showing the icon of an .exe file.
    Build an icon with tools/build_ico.py."""
    data = ico_file.read_bytes()
    reserved, kind, count = struct.unpack_from("<HHH", data)
    assert (reserved, kind) == (0, 1)

    sizes, formats = [], []
    for i in range(count):
        entry = struct.unpack_from("<BBBBHHII", data, 6 + 16 * i)
        width, height, bpp, size, offset = entry[0], entry[1], entry[5], entry[6], entry[7]
        image = data[offset : offset + size]
        sizes.append(width or 256)
        if image.startswith(b"\x89PNG\r\n\x1a\n"):
            formats.append("png")
        else:
            header_size, bmp_width, bmp_height, _planes, bmp_bpp = struct.unpack_from("<IiiHH", image)
            assert (header_size, bmp_width, bmp_height, bmp_bpp, bpp) == (40, width, height * 2, 32, 32), width
            formats.append("bmp")

    assert sizes == _ICO_SIZES
    assert formats == ["bmp"] * 7 + ["png"]


@pytest.mark.unit
@pytest.mark.parametrize("image", list(AppImage))
def test_the_usual_image_exists(image):
    assert image.file(day=date(2026, 7, 14)).is_file()


@pytest.mark.unit
@pytest.mark.parametrize(
    "image, expected",
    [
        (AppImage.FULL, "app_christmas.png"),
        (AppImage.SMALL, "app_christmas_64.png"),
        (AppImage.ICON, "app_christmas.ico"),
    ],
)
def test_app_image_is_the_seasonal_one_during_a_season(image, expected):
    assert image.file(day=date(2026, 12, 24)).name == expected


@pytest.mark.unit
@pytest.mark.parametrize(
    "image, expected", [(AppImage.FULL, "app.png"), (AppImage.SMALL, "app_64.png"), (AppImage.ICON, "app.ico")]
)
def test_app_image_is_the_usual_one_out_of_every_season(image, expected):
    path = image.file(day=date(2026, 7, 14))

    assert path.name == expected
    assert path.is_file()


@pytest.mark.unit
@pytest.mark.parametrize("image", list(AppImage))
def test_app_image_falls_back_to_the_usual_one_if_the_seasonal_one_is_missing(tmp_path, monkeypatch, image):
    usual = tmp_path / f"app{image.size_suffix}{image.extension}"
    usual.write_bytes(b"image")
    monkeypatch.setattr(about, "get_resources_folder", lambda: tmp_path)

    assert image.file(day=date(2026, 12, 24)) == usual


@pytest.mark.unit
def test_app_image_is_today_s_by_default(monkeypatch):
    class _ChristmasEve(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 24)

    monkeypatch.setattr(about, "date", _ChristmasEve)

    assert AppImage.ICON.file().name == "app_christmas.ico"
