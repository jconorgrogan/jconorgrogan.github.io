#!/usr/bin/env python3
"""Zero-dependency structural, SEO, and content hygiene validator."""

from __future__ import annotations

import argparse
import json
import re
import sys
import xml.etree.ElementTree as ET
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

ROOT = Path(__file__).resolve().parent.parent

EXPECTED_FINDING_SLUGS = [
    "chess-white-equals-black",
    "clark-5d-monotile",
    "bitcoin-whitepaper-pdf-crack",
    "risc-zero-soundness-bug",
    "prime-minor-arcs",
    "zfc-wang-tiles",
    "crypto-canary",
]

FORBIDDEN_BUZZWORDS = [
    "elevate",
    "unleash",
    "supercharge",
    "seamless",
    "revolutionary",
    "empower",
    "cutting-edge",
    "intuitive",
]


class PageInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.in_title = False
        self.title_chunks: list[str] = []
        self.meta_name: dict[str, str] = {}
        self.meta_prop: dict[str, str] = {}
        self.canonical: str | None = None
        self.author_links: list[str] = []
        self.byline_dates: list[str] = []
        self.robots: list[str] = []
        self.internal_refs: list[str] = []
        self.all_hrefs: list[str] = []
        self.in_jsonld = False
        self.jsonld_chunks: list[str] = []
        self.jsonld_blocks: list[str] = []
        self.non_jsonld_scripts: int = 0
        self.remote_stylesheets: list[str] = []
        self.ids: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if "id" in attr_map and attr_map["id"]:
            self.ids.add(attr_map["id"])

        t = tag.lower()
        if t == "title":
            self.in_title = True
        elif t == "meta":
            name = attr_map.get("name", "").lower()
            prop = attr_map.get("property", "").lower()
            content = attr_map.get("content", "").strip()
            if name:
                self.meta_name[name] = content
            if name in ("robots", "googlebot"):
                self.robots.extend(re.split(r"[,\s]+", content.lower()))
            if prop:
                self.meta_prop[prop] = content
        elif t == "link":
            rel = {r.strip().lower() for r in attr_map.get("rel", "").split()}
            href = attr_map.get("href", "").strip()
            if "canonical" in rel:
                self.canonical = href
            if "stylesheet" in rel and href.startswith(("http://", "https://")):
                self.remote_stylesheets.append(href)
            if href:
                self.all_hrefs.append(href)
                if href.startswith("/"):
                    self.internal_refs.append(href)
        elif t == "time" and "datetime" in attr_map:
            self.byline_dates.append(attr_map["datetime"])
        elif t in ("a", "area"):
            href = attr_map.get("href", "").strip()
            if "author" in attr_map.get("rel", "").split():
                self.author_links.append(href)
            if href:
                self.all_hrefs.append(href)
                if href.startswith("/") or href.startswith("#"):
                    self.internal_refs.append(href)
        elif t in ("img", "source"):
            src = attr_map.get("src", "").strip()
            if src and src.startswith("/"):
                self.internal_refs.append(src)
        elif t == "script":
            stype = attr_map.get("type", "").strip().lower()
            if stype == "application/ld+json":
                self.in_jsonld = True
                self.jsonld_chunks = []
            else:
                self.non_jsonld_scripts += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
        elif t == "script" and self.in_jsonld:
            self.in_jsonld = False
            self.jsonld_blocks.append("".join(self.jsonld_chunks).strip())

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title_chunks.append(data)
        if self.in_jsonld:
            self.jsonld_chunks.append(data)


def resolve_internal_path(ref: str, current_html: Path) -> Path | None:
    if ref.startswith("#"):
        return current_html
    parsed = urlparse(ref)
    path_str = parsed.path
    if not path_str.startswith("/"):
        return None
    rel = path_str.lstrip("/")
    candidate = ROOT / rel
    if candidate.is_file():
        return candidate
    if candidate.is_dir() and (candidate / "index.html").is_file():
        return candidate / "index.html"
    return None


def find_emojis(text: str) -> list[str]:
    found: list[str] = []
    for ch in text:
        cp = ord(ch)
        if (
            0x1F300 <= cp <= 0x1FAFF
            or 0x2600 <= cp <= 0x27BF
            or cp == 0xFE0F
            or 0x1F1E6 <= cp <= 0x1F1FF
        ):
            found.append(f"U+{cp:04X}")
    return found


def iter_repo_text_files() -> list[Path]:
    files: list[Path] = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        if ".git" in path.parts or "__pycache__" in path.parts:
            continue
        files.append(path)
    return files


def load_blocklist(path_str: str | None) -> list[str]:
    if not path_str:
        return []
    bl_path = Path(path_str).expanduser().resolve()
    if not bl_path.is_file():
        raise FileNotFoundError(f"Blocklist file not found: {bl_path}")
    terms: list[str] = []
    for raw in bl_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            terms.append(line)
    return terms


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate HTML links, SEO/JSON-LD, XML feeds, typography, and optional external blocklist."
    )
    parser.add_argument(
        "--blocklist-file",
        default=None,
        help="Optional path to an external file (one term per line) checked case-insensitively across repo files.",
    )
    args = parser.parse_args()

    try:
        external_blocklist = load_blocklist(args.blocklist_file)
    except FileNotFoundError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    errors: list[str] = []
    html_files = sorted(ROOT.rglob("*.html"))

    expected_html_paths = {
        ROOT / "index.html",
        ROOT / "404.html",
        *(ROOT / "findings" / slug / "index.html" for slug in EXPECTED_FINDING_SLUGS),
    }
    missing_pages = sorted(expected_html_paths - set(html_files))
    for missing in missing_pages:
        errors.append(f"Missing expected HTML page: {missing.relative_to(ROOT)}")

    site_origin = None
    publication_dates: dict[str, str] = {}
    id_index: dict[Path, set[str]] = {}
    parsed_pages: dict[Path, PageInspector] = {}

    for html_path in html_files:
        rel = html_path.relative_to(ROOT)
        content = html_path.read_text(encoding="utf-8")
        inspector = PageInspector()
        inspector.feed(content)
        parsed_pages[html_path] = inspector
        id_index[html_path] = inspector.ids

        title = "".join(inspector.title_chunks).strip()
        if not title:
            errors.append(f"{rel}: missing or empty <title>")
        if not inspector.meta_name.get("description"):
            errors.append(f"{rel}: missing <meta name='description'>")
        if not inspector.canonical:
            errors.append(f"{rel}: missing <link rel='canonical'>")
        else:
            parsed_c = urlparse(inspector.canonical)
            if parsed_c.scheme not in ("http", "https") or not parsed_c.netloc:
                errors.append(f"{rel}: invalid canonical URL {inspector.canonical!r}")
            elif html_path == ROOT / "index.html":
                site_origin = f"{parsed_c.scheme}://{parsed_c.netloc}"

        for og_key in ("og:title", "og:description", "og:url"):
            if not inspector.meta_prop.get(og_key):
                errors.append(f"{rel}: missing <meta property='{og_key}'>")
        for tw_key in ("twitter:card", "twitter:title", "twitter:description"):
            if not inspector.meta_name.get(tw_key):
                errors.append(f"{rel}: missing <meta name='{tw_key}'>")

        if not inspector.jsonld_blocks:
            errors.append(f"{rel}: missing JSON-LD <script type='application/ld+json'>")
        for idx, block in enumerate(inspector.jsonld_blocks, start=1):
            try:
                data = json.loads(block)
            except json.JSONDecodeError as exc:
                errors.append(f"{rel}: invalid JSON-LD block #{idx}: {exc}")
                continue
            if isinstance(data, dict) and data.get("@type") == "TechArticle":
                if data.get("url") != inspector.canonical:
                    errors.append(f"{rel}: article URL differs from canonical URL")
                published = data.get("datePublished", "")
                try:
                    date.fromisoformat(published)
                except (TypeError, ValueError):
                    errors.append(f"{rel}: invalid article publication date")
                    continue
                if published not in inspector.byline_dates or published != inspector.meta_prop.get("article:published_time"):
                    errors.append(f"{rel}: publication dates must agree in the byline, JSON-LD and Open Graph")
                if "/" not in inspector.author_links:
                    errors.append(f"{rel}: missing author link to profile")
                if inspector.canonical:
                    publication_dates[inspector.canonical] = published

        if inspector.non_jsonld_scripts > 0:
            errors.append(f"{rel}: contains {inspector.non_jsonld_scripts} non-JSON-LD <script> tag(s)")
        if inspector.remote_stylesheets:
            errors.append(f"{rel}: contains blocking remote stylesheet(s): {inspector.remote_stylesheets}")

    for html_path, inspector in parsed_pages.items():
        rel = html_path.relative_to(ROOT)
        for ref in inspector.internal_refs:
            resolved = resolve_internal_path(ref, html_path)
            if resolved is None:
                errors.append(f"{rel}: broken internal link {ref!r}")
                continue
            frag = urlparse(ref).fragment
            if frag and resolved in id_index and frag not in id_index[resolved]:
                errors.append(
                    f"{rel}: broken fragment #{frag} in {resolved.relative_to(ROOT)}"
                )

    for required in ("robots.txt", "sitemap.xml", "feed.xml", "llms.txt", "llms-full.txt", "styles.css", "favicon.svg"):
        if not (ROOT / required).is_file():
            errors.append(f"Missing required root file: {required}")

    origin = site_origin or "https://jconorgrogan.github.io"
    article_urls = {f"{origin}/findings/{slug}/" for slug in EXPECTED_FINDING_SLUGS}
    expected_locs = {f"{origin}/", *article_urls}
    for url in sorted(article_urls - publication_dates.keys()):
        errors.append(f"Missing dated TechArticle for {url}")
    for url in sorted(expected_locs):
        path = resolve_internal_path(urlparse(url).path, ROOT / "index.html")
        page = parsed_pages.get(path) if path else None
        if page is None:
            continue  # Missing files reported above.
        if page.canonical != url or page.meta_prop.get("og:url") != url:
            errors.append(f"{url}: canonical and Open Graph URLs must match the page")
        if {"noindex", "none", "nofollow"}.intersection(page.robots):
            errors.append(f"{url}: restrictive robots meta directive")

    sitemap_path = ROOT / "sitemap.xml"
    if sitemap_path.is_file():
        try:
            tree = ET.parse(sitemap_path)
            root = tree.getroot()
            ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
            locs = [el.text.strip() for el in root.findall("sm:url/sm:loc", ns) if el.text]
            if not locs:
                errors.append("sitemap.xml: no <loc> entries found")
            if len(locs) != len(set(locs)):
                errors.append("sitemap.xml: duplicate URL")
            for extra in sorted(set(locs) - expected_locs):
                errors.append(f"sitemap.xml: unexpected URL {extra}")
            missing_locs = sorted(expected_locs - set(locs))
            for ml in missing_locs:
                errors.append(f"sitemap.xml: missing expected URL {ml}")
            for loc in locs:
                parsed_loc = urlparse(loc)
                if f"{parsed_loc.scheme}://{parsed_loc.netloc}" == origin:
                    if resolve_internal_path(parsed_loc.path or "/", ROOT / "index.html") is None:
                        errors.append(f"sitemap.xml: URL does not resolve locally: {loc}")
        except ET.ParseError as exc:
            errors.append(f"sitemap.xml: XML parse error: {exc}")

    feed_path = ROOT / "feed.xml"
    if feed_path.is_file():
        try:
            tree = ET.parse(feed_path)
            root = tree.getroot()
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            entries = root.findall("atom:entry", ns)
            if len(entries) != len(EXPECTED_FINDING_SLUGS):
                errors.append(
                    f"feed.xml: expected {len(EXPECTED_FINDING_SLUGS)} entries, found {len(entries)}"
                )
            feed_urls = set()
            for entry in entries:
                link_el = entry.find("atom:link[@rel='alternate']", ns)
                if link_el is None or not link_el.get("href"):
                    errors.append("feed.xml: entry missing alternate <link>")
                    continue
                href = link_el.get("href", "")
                feed_urls.add(href)
                published = entry.findtext("atom:published", default="", namespaces=ns)
                if published[:10] != publication_dates.get(href):
                    errors.append(f"feed.xml: article publication date mismatch for {href}")
                parsed_href = urlparse(href)
                if f"{parsed_href.scheme}://{parsed_href.netloc}" == origin:
                    if resolve_internal_path(parsed_href.path or "/", ROOT / "index.html") is None:
                        errors.append(f"feed.xml: entry link does not resolve locally: {href}")
            if feed_urls != article_urls:
                errors.append("feed.xml: alternate links must cover the published articles")
        except ET.ParseError as exc:
            errors.append(f"feed.xml: XML parse error: {exc}")

    robots_path = ROOT / "robots.txt"
    if robots_path.is_file():
        robots_text = robots_path.read_text(encoding="utf-8")
        for bot in (
            "Googlebot",
            "Bingbot",
            "CCBot",
            "GPTBot",
            "OAI-SearchBot",
            "ChatGPT-User",
            "ClaudeBot",
            "anthropic-ai",
            "PerplexityBot",
            "Google-Extended",
            "Applebot-Extended",
            "DuckAssistBot",
        ):
            if f"User-agent: {bot}" not in robots_text:
                errors.append(f"robots.txt: missing explicit allow for {bot}")
        robots = RobotFileParser()
        robots.parse(robots_text.splitlines())
        if f"{origin}/sitemap.xml" not in (robots.site_maps() or []):
            errors.append("robots.txt: missing canonical sitemap URL")
        for url in sorted(expected_locs):
            if not robots.can_fetch("Googlebot", url):
                errors.append(f"robots.txt: Googlebot blocked from {url}")

    buzzword_patterns = [
        (word, re.compile(r"\b" + re.escape(word) + r"\b", re.IGNORECASE))
        for word in FORBIDDEN_BUZZWORDS
    ]

    for path in iter_repo_text_files():
        rel = path.relative_to(ROOT)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue

        if path.suffix.lower() in (".html", ".txt", ".xml", ".css", ".md", ".svg"):
            if "\u2014" in text:
                errors.append(f"{rel}: contains forbidden em dash (U+2014)")
            if "\u2013" in text:
                errors.append(f"{rel}: contains forbidden en dash (U+2013)")
            if "\u00b7" in text:
                errors.append(f"{rel}: contains forbidden middot (U+00B7)")

        if external_blocklist:
            lower_text = text.lower()
            for term in external_blocklist:
                if term.lower() in lower_text:
                    errors.append(f"{rel}: matched external blocklist term (redacted)")

        if path.suffix.lower() in (".html", ".txt", ".xml", ".md"):
            for word, pat in buzzword_patterns:
                if pat.search(text):
                    errors.append(f"{rel}: contains forbidden buzzword {word!r}")
            emojis = find_emojis(text)
            if emojis:
                errors.append(f"{rel}: contains forbidden emoji codepoints {sorted(set(emojis))}")

    if errors:
        print(f"FAIL: {len(errors)} issue(s) found:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    bl_note = (
        f", 0 matches against external blocklist ({len(external_blocklist)} terms)"
        if external_blocklist
        else ""
    )
    print(
        f"PASS: {len(html_files)} HTML pages, sitemap.xml, feed.xml, robots.txt, "
        f"llms.txt, llms-full.txt verified (0 broken internal links, 0 JSON-LD/XML errors, "
        f"0 em/en dashes, 0 buzzwords, 0 emojis{bl_note})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
