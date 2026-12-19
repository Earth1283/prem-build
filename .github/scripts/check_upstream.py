#!/usr/bin/env python3
"""Check upstream plugin repositories for new commits since the last release.

Queries each upstream repo's HEAD via `git ls-remote` in parallel and compares
it against the `Upstream commit:` SHA recorded in the latest non-draft GitHub
release (with assets) for that plugin. Writes build flags and cached release
metadata to GITHUB_OUTPUT.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import sys
import urllib.request

PLUGINS = {
    "MCMMO": {
        "out_key": "mcmmo",
        "repo": "mcMMO-Dev/mcMMO",
        "ref": "HEAD",
        "tag_prefix": "mcMMO-build",
    },
    "IRIS": {
        "out_key": "iris",
        "repo": "VolmitSoftware/Iris",
        "ref": "HEAD",
        "tag_prefix": "iris-build",
    },
    "ECO": {
        "out_key": "eco",
        "repo": "Auxilor/EcoItems",
        "ref": "HEAD",
        "tag_prefix": "auto-build",
    },
    "COREPROTECT": {
        "out_key": "coreprotect",
        "repo": "playPro/coreProtect",
        "ref": "refs/heads/master",
        "tag_prefix": "coreprotect-build",
    },
    "NASCRAFT": {
        "out_key": "nascraft",
        "repo": "Bounser/Nascraft",
        "ref": "HEAD",
        "tag_prefix": "nascraft-build",
    },
}

_SHA_RE = re.compile(r"Upstream commit:\*?\*?\s*`?([0-9a-f]{40})`?", re.IGNORECASE)
_HEX40_RE = re.compile(r"[0-9a-f]{40}", re.IGNORECASE)


def extract_upstream_sha(body: str) -> str | None:
    """Return the 40-char lowercase upstream commit SHA from a release body."""
    if not body:
        return None
    match = _SHA_RE.search(body)
    return match.group(1).lower() if match else None


def tag_suffix(tag_name: str, tag_prefix: str) -> int:
    """Extract the numeric suffix after tag_prefix for recency ordering."""
    if not tag_name.startswith(tag_prefix):
        return -1
    rest = tag_name[len(tag_prefix) :]
    if rest and not rest.startswith("-"):
        return -1
    digits = rest.lstrip("-")
    try:
        return int(digits)
    except ValueError:
        return -1


def _match_plugin(tag_name: str) -> str | None:
    """Return the PLUGINS key whose tag_prefix matches tag_name, or None."""
    for key, cfg in PLUGINS.items():
        prefix = cfg["tag_prefix"]
        if tag_name == prefix or tag_name.startswith(prefix + "-"):
            return key
    return None


def fetch_latest_releases(repo: str, token: str, max_pages: int = 10) -> dict[str, dict]:
    """Fetch the latest non-draft release with assets for each plugin."""
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    best: dict[str, tuple[int, dict]] = {}

    for page in range(1, max_pages + 1):
        url = f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}"
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                releases = json.load(resp)
        except Exception as exc:
            print(
                f"warning: release lookup failed for {repo} (page {page}): {exc}",
                file=sys.stderr,
            )
            break

        if not releases:
            break

        for release in releases:
            if release.get("draft"):
                continue
            assets = release.get("assets") or []
            if not assets:
                continue
            tag = release.get("tag_name", "")
            key = _match_plugin(tag)
            if key is None:
                continue

            suffix = tag_suffix(tag, PLUGINS[key]["tag_prefix"])
            current = best.get(key)
            if current is None or suffix > current[0]:
                asset = assets[0]
                best[key] = (
                    suffix,
                    {
                        "tag": tag,
                        "jar": asset["name"],
                        "url": asset["browser_download_url"],
                        "size": asset["size"],
                        "date": release.get("published_at"),
                        "release_url": release.get(
                            "html_url", f"https://github.com/{repo}/releases"
                        ),
                        "upstream_sha": extract_upstream_sha(release.get("body") or ""),
                    },
                )

        if len(releases) < 100:
            break
        if len(best) == len(PLUGINS) and all(
            entry[1]["upstream_sha"] for entry in best.values()
        ):
            break

    return {key: entry[1] for key, entry in best.items()}


def fetch_upstream_head(upstream_repo: str, ref: str) -> str | None:
    """Resolve the current commit SHA of ref in upstream_repo via git ls-remote."""
    url = f"https://github.com/{upstream_repo}.git"
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    try:
        proc = subprocess.run(
            ["git", "ls-remote", url, ref],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
    except Exception as exc:
        print(
            f"warning: git ls-remote failed for {upstream_repo} ({ref}): {exc}",
            file=sys.stderr,
        )
        return None

    if proc.returncode != 0:
        print(
            f"warning: git ls-remote exited {proc.returncode} for {upstream_repo} ({ref}): {proc.stderr.strip()}",
            file=sys.stderr,
        )
        return None

    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == ref and _HEX40_RE.fullmatch(parts[0]):
            return parts[0].lower()

    print(
        f"warning: ref {ref} not found in git ls-remote output for {upstream_repo}",
        file=sys.stderr,
    )
    return None


def main() -> None:
    repo = os.environ.get("REPO", "Earth1283/prem-build")
    token = os.environ.get("GITHUB_TOKEN", "")
    force = os.environ.get("FORCE_BUILD", "").strip().lower() == "true"
    github_output = os.environ.get("GITHUB_OUTPUT", "")

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(PLUGINS)) as pool:
        futures = {
            key: pool.submit(fetch_upstream_head, cfg["repo"], cfg["ref"])
            for key, cfg in PLUGINS.items()
        }
        live_shas = {key: fut.result() for key, fut in futures.items()}

    latest_releases = fetch_latest_releases(repo, token)

    build_flags: dict[str, bool] = {}
    existing_releases: dict[str, dict] = {}

    for key, cfg in PLUGINS.items():
        live_sha = live_shas.get(key)
        release = latest_releases.get(key)
        last_sha = release.get("upstream_sha") if release else None

        if release:
            existing_releases[key] = {
                field: release[field]
                for field in ("tag", "jar", "url", "size", "date", "release_url")
            }

        should_build = force or not live_sha or not last_sha or live_sha != last_sha
        build_flags[cfg["out_key"]] = should_build

        if force:
            reason = "forced"
        elif not live_sha:
            reason = "upstream lookup failed (fail-open)"
        elif not release:
            reason = "no prior release"
        elif not last_sha:
            reason = f"no upstream SHA in {release['tag']}"
        elif live_sha != last_sha:
            reason = f"upstream {live_sha[:7]} != last {last_sha[:7]}"
        else:
            reason = f"upstream {live_sha[:7]} matches {release['tag']}"

        status = "BUILD" if should_build else "SKIP"
        print(f"{key}: {status} ({reason})")

    any_build = any(build_flags.values())
    existing_json = json.dumps(existing_releases, separators=(",", ":"))

    if github_output:
        with open(github_output, "a", encoding="utf-8") as fh:
            fh.write(f"any_build={'true' if any_build else 'false'}\n")
            for out_key, flag in build_flags.items():
                fh.write(f"{out_key}_build={'true' if flag else 'false'}\n")
            fh.write(f"existing_releases={existing_json}\n")


if __name__ == "__main__":
    main()
