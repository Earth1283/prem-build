#!/usr/bin/env python3
"""Fills site/template.html with live build metadata and writes dist/index.html.

Reads job outputs from the calling workflow via env vars. For any plugin whose
build didn't succeed (or whose outputs are missing), falls back to the most
recent matching release from the GitHub API so the page always shows a real,
downloadable jar.
"""
import json
import os
import shutil
import urllib.request
from datetime import datetime, timezone

REPO = os.environ.get("REPO", "Earth1283/prem-build")
TOKEN = os.environ.get("GITHUB_TOKEN", "")
PRODUCTS = {
    "IRIS": ("Iris", "World generation, reimagined.", "Generate custom terrain, biomes and structures for your next Minecraft world.", "VolmitSoftware/Iris"),
    "MCMMO": ("mcMMO", "Every swing earns experience.", "Turn mining, fishing and combat into RPG skills with unlockable abilities.", "mcMMO-Dev/mcMMO"),
    "ECO": ("EcoItems", "Make every item your own.", "Create custom weapons, tools and armor with effects that trigger as players use them.", "Auxilor/EcoItems"),
    "COREPROTECT": ("CoreProtect", "Undo the damage.", "Inspect block changes and roll back griefing in a specific area or time range.", "playPro/coreProtect"),
    "NASCRAFT": ("Nascraft", "A market that moves with you.", "Let supply and demand set item prices as players trade on your server.", "Bounser/Nascraft"),
}


TEMPLATE_PATH = os.environ.get("TEMPLATE_PATH", "site/template.html")
OUT_DIR = os.environ.get("OUT_DIR", "dist")

PLUGINS = {
    "MCMMO": {"tag_prefix": "mcMMO-build"},
    "IRIS": {"tag_prefix": "iris-build"},
    "ECO": {"tag_prefix": "auto-build"},
    "COREPROTECT": {"tag_prefix": "coreprotect-build"},
    "NASCRAFT": {"tag_prefix": "nascraft-build"},
}

_ALL_RELEASES_CACHE = None


def load_existing_releases():
    raw = os.environ.get("EXISTING_RELEASES_JSON", "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError as exc:
        print(f"warning: invalid EXISTING_RELEASES_JSON: {exc}")
        return {}


def human_size(num_bytes):
    try:
        n = float(num_bytes)
    except (TypeError, ValueError):
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} {unit}"
        n /= 1024
    return "—"


def human_date(iso_or_none):
    if not iso_or_none:
        return datetime.now(timezone.utc).strftime("%-d %b %Y")
    try:
        dt = datetime.strptime(iso_or_none, "%Y-%m-%dT%H:%M:%SZ")
        return dt.strftime("%-d %b %Y")
    except ValueError:
        return datetime.now(timezone.utc).strftime("%-d %b %Y")


def _load_all_releases():
    global _ALL_RELEASES_CACHE
    if _ALL_RELEASES_CACHE is not None:
        return _ALL_RELEASES_CACHE

    headers = {"Accept": "application/vnd.github+json"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"

    all_releases = []
    for page in range(1, 9):  # up to 800 releases
        url = f"https://api.github.com/repos/{REPO}/releases?per_page=100&page={page}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                releases = json.load(resp)
        except Exception as exc:  # network / API issues shouldn't break the deploy
            print(f"warning: release lookup failed (page {page}): {exc}")
            break
        if not releases:
            break
        all_releases.extend(releases)
        if len(releases) < 100:
            break

    _ALL_RELEASES_CACHE = all_releases
    return _ALL_RELEASES_CACHE


def fetch_latest_release(tag_prefix):
    """Fallback: ask the GitHub API for the newest release matching a tag prefix.

    This repo's release history has tag numbers that don't always increase
    monotonically with time (workflow re-runs / renames reset run_number in
    the past), so `published_at` on its own isn't a trustworthy recency
    signal. Instead we page through releases, collect every match for this
    prefix, and pick the one with the highest numeric suffix in its tag
    (e.g. mcMMO-build-373 > mcMMO-build-99, auto-build-20260812 > ...-20260811).
    """
    matches = [
        r
        for r in _load_all_releases()
        if not r.get("draft")
        and r.get("assets")
        and (
            r.get("tag_name", "") == tag_prefix
            or r.get("tag_name", "").startswith(tag_prefix + "-")
        )
    ]

    if not matches:
        return None

    def suffix(release):
        tag = release.get("tag_name", "")
        digits = tag[len(tag_prefix):].lstrip("-")
        try:
            return int(digits)
        except ValueError:
            return -1

    matches.sort(key=suffix, reverse=True)
    latest = matches[0]
    asset = latest["assets"][0]
    return {
        "tag": latest["tag_name"],
        "jar": asset["name"],
        "url": asset["browser_download_url"],
        "size": asset["size"],
        "date": latest.get("published_at"),
        "release_url": latest.get("html_url", f"https://github.com/{REPO}/releases"),
    }


def resolve_plugin(key, existing_releases=None):
    result = os.environ.get(f"{key}_RESULT", "")
    tag = os.environ.get(f"{key}_TAG", "")
    jar = os.environ.get(f"{key}_JAR", "")
    url = os.environ.get(f"{key}_URL", "")
    size = os.environ.get(f"{key}_SIZE", "")

    if result == "success" and tag and jar and url:
        return {
            "STATUS_CLASS": "status--pass",
            "STATUS_TEXT": "Passing",
            "TAG": tag,
            "JAR": jar,
            "URL": url,
            "SIZE": human_size(size),
            "DATE": human_date(None),
            "RELEASE_URL": f"https://github.com/{REPO}/releases/tag/{tag}",
        }

    fallback = (existing_releases or {}).get(key) or fetch_latest_release(
        PLUGINS[key]["tag_prefix"]
    )
    if fallback:
        tag = fallback["tag"]
        jar = fallback["jar"]
        url = fallback["url"]
        size = fallback["size"]
        date_str = human_date(fallback.get("date"))
        release_url = fallback.get("release_url", f"https://github.com/{REPO}/releases")
        if result == "skipped":
            status_class, status_text = "status--pass", "Up to date"
        elif result == "failure":
            status_class, status_text = "status--fail", "Failed"
        else:
            status_class, status_text = "status--unknown", "Unknown"
    else:
        tag, jar, url = tag or "unavailable", jar or "—", url or "#"
        size = size or None
        date_str = "—"
        release_url = f"https://github.com/{REPO}/releases"
        status_class = "status--fail" if result == "failure" else "status--unknown"
        status_text = "Failed" if result == "failure" else "Unknown"

    return {
        "STATUS_CLASS": status_class,
        "STATUS_TEXT": status_text,
        "TAG": tag,
        "JAR": jar,
        "URL": url,
        "SIZE": human_size(size),
        "DATE": date_str,
        "RELEASE_URL": release_url,
    }


def main():
    with open(TEMPLATE_PATH, "r", encoding="utf-8") as f:
        html = f.read()

    replacements = {
        "REPO_URL": f"https://github.com/{REPO}",
        "YEAR": str(datetime.now(timezone.utc).year),
        "DEPLOY_TIME": datetime.now(timezone.utc).strftime("%-d %b %Y, %H:%M UTC"),
    }

    start, rest = html.split("<!-- product -->")
    panel, end = rest.split("<!-- end product -->")
    panels = []
    nav = []
    existing_releases = load_existing_releases()
    for key, (name, slogan, description, source) in PRODUCTS.items():
        data = resolve_plugin(key, existing_releases)
        data.update(KEY=key, NAME=name, SLOGAN=slogan, DESCRIPTION=description, SOURCE=source)
        item = panel
        for field, value in data.items():
            item = item.replace("{{" + field + "}}", str(value))
        if data["URL"] == "#":
            item = item.replace('href="#" download>Download', 'href="' + data["RELEASE_URL"] + '">Releases')
        if key == "IRIS":
            item = item.replace("<h2>Iris</h2>", "<h1>Iris</h1>", 1)
        panels.append(item)
        nav.append(f'<a href="#{key}">{name}</a>')
    html = start.replace("{{NAV}}", "".join(nav)) + "".join(panels) + end
    shutil.copytree(os.path.join(os.path.dirname(__file__), "assets"),
                    os.path.join(OUT_DIR, "assets"), dirs_exist_ok=True)

    for placeholder, value in replacements.items():
        html = html.replace("{{" + placeholder + "}}", value)

    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, "index.html"), "w", encoding="utf-8") as f:
        f.write(html)

    with open(os.path.join(OUT_DIR, ".nojekyll"), "w", encoding="utf-8") as f:
        f.write("")

    redirect_html = """<!doctype html>
<html><head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="0; url=/prem-build/">
<link rel="canonical" href="/prem-build/">
<script>location.replace('/prem-build/');</script>
<title>Redirecting…</title>
</head><body>Redirecting to <a href="/prem-build/">/prem-build/</a>…</body></html>
"""
    with open(os.path.join(OUT_DIR, "404.html"), "w", encoding="utf-8") as f:
        f.write(redirect_html)

    print(f"Wrote {OUT_DIR}/index.html, 404.html, .nojekyll")


if __name__ == "__main__":
    main()
