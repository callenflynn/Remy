#!/usr/bin/env python3
"""Deterministic post-processing for nsDocs-generated Remy docs.

- Scope hook: <body class="remy-wiki"> for wiki.css selectors.
- Site links: brand row gains links back to the marketing site + GitHub.
- Edit links: nsDocs assumes repo-root docs/wiki-src; ours lives under
  website/, so rewrite to the real path.
- Dark-only: force data-theme="dark" (theme toggle is off; without this a
  stored cross-site nsdocs-theme value or light OS preference would flip
  the inline theme rules).

Fails loudly if any expected pattern is missing.
"""

import glob
import sys

BRAND = '<a class="brand" href="index.html">Remy<span> docs</span></a>'
# Brand mark served from the marketing site's public assets. Relative
# (not deployment-absolute) so it resolves on the deployed /Remy/docs/
# pages, local previews, and file:// — and stays clear of verify-site's
# absolute-root `src="/` base-path-leak check. All docs pages are flat
# in docs/, so one `../` level is correct everywhere.
BRAND_MARK = '<img class="remy-brand-mark" src="../remy-logo.svg" alt="" width="22" height="22" aria-hidden="true">'
SITELINKS = (
    BRAND
    + '<nav class="remy-sitelinks" aria-label="Site">'
    + '<a href="/Remy/">Remy site</a>'
    + '<a href="https://github.com/callenflynn/Remy">GitHub</a>'
    + "</nav>"
)
THEME_SRC = "var theme = stored || (window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');"
THEME_DST = "var theme = 'dark'; /* Remy docs are dark-only by design */"

files = sorted(glob.glob("docs/wiki/*.html"))
if not files:
    print("postprocess-docs.py: error: no docs/wiki/*.html found", file=sys.stderr)
    sys.exit(1)

for path in files:
    with open(path, encoding="utf-8") as f:
        html = f.read()
    orig = html
    assert "<body>" in html, f"{path}: expected <body> hook point"
    html = html.replace("<body>", '<body class="remy-wiki">', 1)
    assert BRAND in html, f"{path}: expected brand anchor"
    html = html.replace(BRAND, SITELINKS.replace(BRAND, BRAND_MARK + BRAND, 1), 1)
    # Index page has no edit link; article pages must point at the real
    # website/docs/wiki-src/ path (nsDocs assumes a repo-root docs/).
    if 'class="edit-link"' in html:
        assert "/edit/main/docs/wiki-src/" in html, (
            f"{path}: unexpected edit-link shape"
        )
        html = html.replace(
            "/edit/main/docs/wiki-src/", "/edit/main/website/docs/wiki-src/"
        )
    assert THEME_SRC in html, f"{path}: expected theme script"
    html = html.replace(THEME_SRC, THEME_DST, 1)
    assert html != orig, f"{path}: no changes applied"
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)

print(f"postprocess-docs.py: processed {len(files)} pages")
