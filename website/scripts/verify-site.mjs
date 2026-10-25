// Verify the built static site: expected routes, docs pages, assets,
// install commands, and base-path consistency. Fails nonzero on any miss.
import { existsSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

const dist = new URL("../dist/", import.meta.url).pathname;
let failures = 0;

function need(path, label) {
  if (!existsSync(join(dist, path))) {
    console.error(`MISSING: ${path} (${label})`);
    failures += 1;
  }
}

function needIn(path, snippets, label) {
  const full = join(dist, path);
  if (!existsSync(full)) {
    console.error(`MISSING: ${path} (${label})`);
    failures += 1;
    return;
  }
  const text = readFileSync(full, "utf8");
  for (const s of snippets) {
    if (!text.includes(s)) {
      console.error(`ABSENT in ${path}: ${s.slice(0, 80)} (${label})`);
      failures += 1;
    }
  }
}

// Marketing routes (Astro trailingSlash default: directory indexes).
for (const p of ["index.html", "features/index.html", "installation/index.html", "about/index.html"]) {
  need(p, "marketing route");
}

// Docs pages staged from nsDocs.
const docs = [
  "index.html",
  "getting-started.html",
  "installation.html",
  "configuration.html",
  "providers-and-models.html",
  "tools-and-security.html",
  "memory.html",
  "interface.html",
  "orchestration.html",
  "troubleshooting.html",
  "updates.html",
  "development.html",
];
for (const d of docs) need(join("docs", d), "docs page");

// Brand + sharing assets.
for (const a of ["favicon.svg", "og-image.svg", "robots.txt", "wiki.css", "remy-logo.svg", "remy-wordmark.svg"]) {
  need(a, "asset");
}
needIn("index.html", ["remy-wordmark.svg", 'alt="Remy"'], "header/footer brand");
needIn("favicon.svg", ["#FF3B00"], "favicon brand mark");
needIn("og-image.svg", ["#FF3B00", "evenodd"], "og-image brand mark");

// Verified install commands must appear (homepage close + installation page).
needIn("installation/index.html", [
  "curl -fsSL https://raw.githubusercontent.com/callenflynn/Remy/main/install.sh | sh",
  "sh -s -- --channel nightly",
  "irm https://raw.githubusercontent.com/callenflynn/Remy/main/install.ps1 | iex",
  "$env:REMY_CHANNEL",
  // Brand identity moved from an inline placeholder SVG (which carried
  // the raw #FF3B00 hex) to the canonical wordmark asset.
  "remy-wordmark.svg",
], "install commands + brand");
needIn("index.html", ["Your agent,", "Install Remy"], "homepage");

// Docs must carry the Remy restyle hook, site links, and fixed edit paths.
needIn(join("docs", "index.html"), [
  "remy-wiki",
  "remy-sitelinks",
  "/Remy/wiki.css",
  "remy-brand-mark",
  "../remy-logo.svg",
], "docs identity");
needIn(join("docs", "configuration.html"), [
  "website/docs/wiki-src/configuration.md",
], "edit-link path");

// No localhost/absolute-root asset leaks that would break the /Remy prefix.
for (const f of readdirSync(join(dist, "docs"))) {
  if (!f.endsWith(".html")) continue;
  const text = readFileSync(join(dist, "docs", f), "utf8");
  for (const bad of ['href="/wiki.css"', 'src="/', 'href="http://localhost']) {
    if (text.includes(bad)) {
      console.error(`BASE-PATH LEAK in docs/${f}: ${bad}`);
      failures += 1;
    }
  }
}

if (failures > 0) {
  console.error(`verify-site: ${failures} failure(s)`);
  process.exit(1);
}
console.log("verify-site: OK");
