#!/usr/bin/env python3
"""Check the app's translations (clicker4ai/web/i18n) against app.js.

Errors (exit 1):
  - a key app.js uses that en.json lacks
  - a key in en.json that app.js no longer uses
  - a key in a translation that en.json lacks
  - a translated text whose {placeholders} differ from the English one
  - a plural entry without its "other" form
  - languages.json and the *.json files out of step

A key a translation lacks is not an error (the app shows the English text);
the report lists how many each language is missing, and -v names them.

Usage: python3 scripts/i18n_check.py [-v]
"""
import json
import re
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "clicker4ai" / "web"
I18N = WEB / "i18n"
KEY = r"[a-z_]+\.[A-Za-z0-9_]+"


def texts(v):
    """The strings of one entry: itself, or each of its plural forms."""
    return list(v.values()) if isinstance(v, dict) else [v]


def placeholders(v):
    return {frozenset(re.findall(r"\{(\w+)\}", s)) for s in texts(v)}


def main() -> int:
    verbose = "-v" in sys.argv[1:]
    errors = []
    src = (WEB / "app.js").read_text()
    en = json.loads((I18N / "en.json").read_text())

    # t("a.b") / tn("a.b") must exist; any other "a.b" literal is a key
    # kept in a table (NAV_TABS, MODE_INFO…) and counts as used
    called = set(re.findall(r'\btn?\("(' + KEY + r')"', src))
    literals = set(re.findall(r'"(' + KEY + r')"', src))
    # "state." + x builds keys at run time: the whole namespace is used
    prefixes = set(re.findall(r'"([a-z_]+\.)"\s*\+', src))
    for k in sorted(called - set(en)):
        errors.append(f"en.json lacks {k} (used in app.js)")
    for k in sorted(set(en) - literals):
        if not any(k.startswith(p) for p in prefixes):
            errors.append(f"en.json has {k}, app.js does not use it")
    for k, v in en.items():
        if isinstance(v, dict) and "other" not in v:
            errors.append(f"en {k}: plural without \"other\"")

    langs = json.loads((I18N / "languages.json").read_text())
    files = {p.stem for p in I18N.glob("*.json")} - {"languages"}
    for code in sorted(set(langs) - files):
        errors.append(f"languages.json lists {code}, no {code}.json")
    for code in sorted(files - set(langs)):
        errors.append(f"{code}.json is not in languages.json")

    report = []
    for code in sorted(files - {"en"}):
        d = json.loads((I18N / f"{code}.json").read_text())
        for k in sorted(set(d) - set(en)):
            errors.append(f"{code}.json has {k}, en.json does not")
        for k in sorted(set(d) & set(en)):
            if isinstance(d[k], dict) and "other" not in d[k]:
                errors.append(f"{code} {k}: plural without \"other\"")
            want = set().union(*placeholders(en[k]))
            for got in placeholders(d[k]):
                if got != want:
                    errors.append(f"{code} {k}: placeholders {sorted(got)}, "
                                  f"en has {sorted(want)}")
        missing = sorted(set(en) - set(d))
        report.append(f"{code}: {len(en) - len(missing)}/{len(en)} translated")
        if verbose:
            report.extend(f"  missing {k}" for k in missing)

    print(f"en: {len(en)} keys")
    print("\n".join(report))
    for e in errors:
        print("ERROR", e)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
