# Remy website

Marketing site + documentation for Remy. Static Astro build deployed to
GitHub Pages at `https://callenflynn.github.io/Remy/`. Isolated from the
Rust workspace — nothing here affects `cargo` builds or release workflows.

## Prerequisites

- Node.js 20+ (`node --version`)
- Python 3.9+ with a venv (for nsDocs; never system pip)

```sh
python3 -m venv .venv-docs
.venv-docs/bin/pip install -r requirements-docs.txt
```

`requirements-docs.txt` pins nsDocs to a verified commit
(`26a8e7f`) — no floating tags.

## Commands

```sh
npm install        # locked JS deps (package-lock.json committed)
npm run dev        # local preview at localhost:4321 (run docs:build first for /docs/ routes)
npm run docs:build # nsDocs: docs/wiki-src/*.md -> docs/wiki/*.html -> public/docs/
npm run build      # docs + Astro production build into dist/
npm run check      # astro check + dist/ output verification
npm run preview    # serve dist/ locally
```

`npm run build` fails closed: docs generation, post-processing, and the
Astro build each abort on error, and `verify-site.mjs` refuses incomplete
output (missing routes, pages, assets, or install commands).

Local docs preview: generated pages reference `/Remy/wiki.css` (the
production base path), so open them via
`npm run preview` after `npm run build`, not via `npm run dev`.

## How docs work

Markdown lives in `docs/wiki-src/`. `nsdocs.yml` configures sections,
accent `#FF3B00`, and dark-only mode. `scripts/postprocess-docs.py`
adds the `remy-wiki` CSS hook, site/GitHub header links, correct
`website/docs/wiki-src/` edit-link paths, and forces the dark theme.
`public/wiki.css` carries the Remy visual identity. Generated
`docs/wiki/` is gitignored; `public/docs/` is rebuilt every build.

## Deployment

Pushes/PRs to `main` run `.github/workflows/deploy-website.yml`:
build + verify on PRs (no deploy), build + verify + Pages deploy on
`main`. One-time repo setting: **Settings → Pages → Source: GitHub
Actions**.
