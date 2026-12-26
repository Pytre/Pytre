#!/usr/bin/env bash
# Catalogs of the translated texts, see Pytre_Core/i18n.py and babel.cfg. Needs Babel (requirements-dev.txt).
#   tools/i18n.sh extract      write the texts found in the code to the template (pytre.pot)
#   tools/i18n.sh update       bring each language's catalog (.po) in line with the template
#   tools/i18n.sh compile      write the compiled catalogs (.mo) the application reads
#   tools/i18n.sh init <lang>  start the catalog of a new language, e.g. "de"
# Usual round: extract, update, translate the new or fuzzy entries of each .po, compile.
# Each step leaves the files untouched when there's nothing new, so they only show in git diff when they change.
set -euo pipefail
cd "$(dirname "$0")/.." # the repository root, next to babel.cfg

LOCALES="Pytre_Core/res/locales"
DOMAIN="pytre" # Pytre_Core/i18n.py DOMAIN
TEMPLATE="$LOCALES/$DOMAIN.pot"

extract() {
    # no header and no locations: the template only changes when a text does
    local new
    new="$(mktemp)"
    trap 'rm -f "$new"' RETURN
    pybabel -q extract -F babel.cfg --no-location --sort-output --no-wrap --omit-header -o "$new" .
    if [[ -f "$TEMPLATE" ]] && cmp -s "$new" "$TEMPLATE"; then
        echo "$TEMPLATE already up to date"
    else
        mkdir -p "$LOCALES"
        cp "$new" "$TEMPLATE"
        echo "$TEMPLATE written"
    fi
}

update() {
    # checked first: an update rewrites the date in the header of each catalog, even with nothing new. The check
    # compares the catalogs as the update would write them, so it takes the same writing options.
    local options=(-i "$TEMPLATE" -d "$LOCALES" -D "$DOMAIN" --no-wrap --ignore-obsolete)
    if pybabel -q update --check --ignore-pot-creation-date "${options[@]}" 2>/dev/null; then
        echo "catalogs already up to date"
    else
        pybabel update "${options[@]}"
    fi
}

compile() {
    # fuzzy entries aren't compiled: their texts show in English until checked
    pybabel compile -d "$LOCALES" -D "$DOMAIN" --statistics
}

init() {
    local lang="${1:?usage: tools/i18n.sh init <lang>}"
    pybabel init -i "$TEMPLATE" -d "$LOCALES" -D "$DOMAIN" -l "$lang" --no-wrap
}

case "${1:-}" in
    extract) extract ;;
    update) update ;;
    compile) compile ;;
    init) init "${2:-}" ;;
    *)
        sed -n '2,8p' "$0" | sed 's/^# \{0,1\}//'
        exit 1
        ;;
esac
