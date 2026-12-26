"""
Tests for the catalogs shipped in Pytre_Core/res/locales: up to date with the code, compiled, and fully translated
for the languages of COMPLETE_LANGUAGES.
They guard against a text forgotten in the catalogs - at runtime a missing translation only shows in English.
On a failure, run the steps of tools/i18n.sh: extract, update, translate, compile.
"""

import gettext
import io
from pathlib import Path

import pytest
from babel.messages.catalog import Catalog
from babel.messages.extract import extract_from_dir
from babel.messages.frontend import parse_mapping_cfg
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po

from Pytre_Core import i18n
from Pytre_Core.i18n import Language

ROOT = Path(__file__).resolve().parents[3]
LOCALES = i18n.locales_folder()
TEMPLATE = LOCALES / f"{i18n.DOMAIN}.pot"

# languages whose every text must be translated. Another one may be partly translated, its missing texts showing in
# English: add it here once it's complete.
COMPLETE_LANGUAGES: tuple[Language, ...] = (Language.FR,)

MessageKey = tuple[str | None, str | tuple[str, ...]]  # context, then the text or its singular and plural


def catalog_languages() -> list[str]:
    """Codes of the languages having a catalog"""
    return sorted(folder.name for folder in LOCALES.iterdir() if po_file(folder.name).is_file())


def po_file(language: str) -> Path:
    return LOCALES / language / "LC_MESSAGES" / f"{i18n.DOMAIN}.po"


def read_catalog(file: Path) -> Catalog:
    with open(file, "rb") as f:
        return read_po(f)


def message_key(context: str | None, message_id: str | tuple[str, ...] | list[str]) -> MessageKey:
    """Babel gives the singular and plural of a text as a tuple, typed as a list too: always a tuple here"""
    return context, message_id if isinstance(message_id, str) else tuple(message_id)


def message_keys(catalog: Catalog) -> set[MessageKey]:
    """Texts of `catalog`, its header left out"""
    return {message_key(message.context, message.id) for message in catalog if message.id}


def code_message_keys() -> set[MessageKey]:
    """Texts found in the code, as tools/i18n.sh extract finds them: same mapping, Babel's default keywords"""
    with open(ROOT / "babel.cfg", encoding="utf-8") as f:
        method_map, options_map = parse_mapping_cfg(f)

    return {
        message_key(context, message)
        for _file, _line, message, _comments, context in extract_from_dir(ROOT, method_map, options_map)
    }


# ================================================================================
# Fixtures
# ================================================================================


@pytest.fixture(autouse=True)
def restore_active_language(monkeypatch):
    """activate_language() changes the state of the module: each test gets back the one it started with"""
    monkeypatch.setattr(i18n, "_translator", i18n._translator)
    monkeypatch.setattr(i18n, "_active", i18n._active)


# ================================================================================
# Template
# ================================================================================


@pytest.mark.unit
def test_template_has_every_text_of_the_code_and_only_them():
    template_keys = message_keys(read_catalog(TEMPLATE))
    code_keys = code_message_keys()

    assert code_keys - template_keys == set(), "texts missing from the template: run tools/i18n.sh extract"
    assert template_keys - code_keys == set(), "texts no longer in the code: run tools/i18n.sh extract"


# ================================================================================
# Catalogs of the languages
# ================================================================================


@pytest.mark.unit
def test_every_language_has_its_catalog_and_every_catalog_its_language():
    """English is the language the texts are written in: it needs none"""
    translated = {language.value for language in Language if language not in (Language.SYSTEM, Language.EN)}

    assert set(catalog_languages()) == translated


@pytest.mark.unit
@pytest.mark.parametrize("language", catalog_languages())
def test_catalog_has_the_texts_of_the_template_and_only_them(language):
    catalog = read_catalog(po_file(language))
    template_keys = message_keys(read_catalog(TEMPLATE))

    assert message_keys(catalog) == template_keys, "catalog out of date: run tools/i18n.sh update"
    assert not catalog.obsolete, "obsolete texts left in the catalog: run tools/i18n.sh update"


@pytest.mark.unit
@pytest.mark.parametrize("language", COMPLETE_LANGUAGES)
def test_catalog_of_a_complete_language_has_every_text_translated(language):
    """A fuzzy translation isn't compiled: its text would show in English"""
    catalog = read_catalog(po_file(language.value))

    untranslated = []
    for message in catalog:
        if not message.id:
            continue
        forms = message.string if isinstance(message.string, tuple) else (message.string,)
        if message.fuzzy or not all(forms):
            untranslated.append(message.id)

    assert untranslated == [], "texts to translate, or fuzzy ones to check"


@pytest.mark.unit
@pytest.mark.parametrize("language", catalog_languages())
def test_compiled_catalog_matches_its_source(language):
    compiled = io.BytesIO()
    write_mo(compiled, read_catalog(po_file(language)))

    assert po_file(language).with_suffix(".mo").read_bytes() == compiled.getvalue(), "run tools/i18n.sh compile"


@pytest.mark.unit
@pytest.mark.parametrize("language", catalog_languages())
def test_compiled_catalog_is_found_for_its_language(language):
    """Its place matches the one gettext looks it up at, from Pytre_Core/i18n.py"""
    assert i18n.activate_language(Language(language)) is Language(language)

    assert type(i18n._translator) is gettext.GNUTranslations


@pytest.mark.unit
def test_french_catalog_has_two_plural_forms():
    """As gettext usually has them for French, 0 taking the singular - not CLDR's three forms Babel would write"""
    catalog = read_catalog(po_file(Language.FR.value))

    assert catalog.num_plurals == 2
    assert catalog.plural_expr == "(n > 1)"
