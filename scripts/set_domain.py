#!/usr/bin/env python3
"""Switch the canonical site origin and manage GitHub Pages CNAME."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HOST = "jconorgrogan.github.io"
TARGET_FILES = [
    "robots.txt",
    "sitemap.xml",
    "feed.xml",
    "llms.txt",
    "llms-full.txt",
]


def normalize_host(raw: str) -> str:
    value = raw.strip()
    value = re.sub(r"^https?://", "", value, flags=re.IGNORECASE)
    value = value.rstrip("/")
    if not value or "/" in value or " " in value:
        raise ValueError(f"Invalid domain or origin: {raw!r}")
    return value.lower()


def detect_current_origin() -> str:
    sitemap = ROOT / "sitemap.xml"
    if sitemap.exists():
        m = re.search(r"<loc>(https?://[^/<]+)", sitemap.read_text(encoding="utf-8"))
        if m:
            return m.group(1)
    index = ROOT / "index.html"
    if index.exists():
        m = re.search(
            r'<link\s+rel="canonical"\s+href="(https?://[^/"]+)',
            index.read_text(encoding="utf-8"),
        )
        if m:
            return m.group(1)
    return f"https://{DEFAULT_HOST}"


def iter_site_files() -> list[Path]:
    files: list[Path] = []
    for name in TARGET_FILES:
        path = ROOT / name
        if path.exists():
            files.append(path)
    files.extend(sorted(ROOT.rglob("*.html")))
    return files


def replace_origin(text: str, old_origin: str, new_origin: str) -> str:
    # Preserve links to separate GitHub Pages sub-repositories (e.g. /crypto-canary, /SpiralOfTheodorus)
    pattern = re.compile(
        re.escape(old_origin) + r"(?!/(?:crypto-canary|SpiralOfTheodorus)\b)"
    )
    return pattern.sub(new_origin, text)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Update canonical origin across the site and configure CNAME."
    )
    parser.add_argument(
        "domain",
        help="Target domain or https:// origin (e.g. conorgrogan.com or jconorgrogan.github.io)",
    )
    args = parser.parse_args()

    try:
        new_host = normalize_host(args.domain)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    old_origin = detect_current_origin()
    new_origin = f"https://{new_host}"

    updated = 0
    if old_origin != new_origin:
        for path in iter_site_files():
            original = path.read_text(encoding="utf-8")
            rewritten = replace_origin(original, old_origin, new_origin)
            if rewritten != original:
                path.write_text(rewritten, encoding="utf-8")
                updated += 1

    cname_path = ROOT / "CNAME"
    if new_host == DEFAULT_HOST:
        if cname_path.exists():
            cname_path.unlink()
            cname_status = "removed CNAME"
        else:
            cname_status = "no CNAME needed"
    else:
        cname_path.write_text(f"{new_host}\n", encoding="utf-8")
        cname_status = f"wrote CNAME ({new_host})"

    print(
        f"Origin: {old_origin} -> {new_origin} | Updated {updated} files | {cname_status}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
