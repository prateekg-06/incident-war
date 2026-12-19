"""Fetchers for real-world public post-mortems, system logs, and git commit diffs."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE_DIR = PROJECT_ROOT / "data" / "public_cache"

DFDS_CONTENTS_URL = "https://api.github.com/repos/dfds/postmortems/contents/"
LOGHUB_LINUX_RAW_URL = (
    "https://raw.githubusercontent.com/logpai/loghub/master/Linux/Linux_2k.log"
)
ERROR_LINE_RE = re.compile(
    r"(error|fail|timeout|refused|kill|panic|exception|denied|segfault)",
    re.IGNORECASE,
)


class PublicPostmortem(BaseModel):
    """A real-world production post-mortem document."""

    filename: str
    title: str
    content: str
    source_url: str
    fetched_at: str


class GitCommitDiff(BaseModel):
    """A git commit with its metadata and unified diff patch."""

    sha: str
    author: str
    timestamp: str
    message: str
    diff: str
    repo: str


def _github_headers() -> dict[str, str]:
    return {
        "Accept": "application/vnd.github+json",
        "User-Agent": "incident-war-hackathon-agent",
    }


def _load_json_if_exists(path: Path) -> Any | None:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return None


def _extract_markdown_title(content: str, fallback: str) -> str:
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip()
    return fallback


async def fetch_public_postmortems(
    limit: int = 6,
    cache_dir: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[PublicPostmortem]:
    """Fetch real public cloud/Kubernetes post-mortems from dfds/postmortems on GitHub.

    Falls back to cached or bundled fallback fixtures if GitHub is unreachable or rate-limited.
    """
    cache_root = cache_dir or DEFAULT_CACHE_DIR
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_file = cache_root / "postmortems.json"
    fallback_file = cache_root / "postmortems_fallback.json"

    try:
        async with httpx.AsyncClient(
            timeout=15.0, headers=_github_headers(), transport=transport
        ) as client:
            resp = await client.get(DFDS_CONTENTS_URL)
            resp.raise_for_status()
            entries = resp.json()

            md_entries = [
                item
                for item in entries
                if isinstance(item, dict)
                and item.get("type") == "file"
                and str(item.get("name", "")).lower().endswith(".md")
                and str(item.get("name", "")).lower()
                not in {"readme.md", "template.md"}
                and item.get("download_url")
            ][:limit]

            now_iso = datetime.now(timezone.utc).isoformat()
            results: list[PublicPostmortem] = []
            for item in md_entries:
                raw_resp = await client.get(item["download_url"])
                raw_resp.raise_for_status()
                text = raw_resp.text
                name = str(item["name"])
                results.append(
                    PublicPostmortem(
                        filename=name,
                        title=_extract_markdown_title(text, name),
                        content=text[:6000],
                        source_url=str(item.get("html_url") or item["download_url"]),
                        fetched_at=now_iso,
                    )
                )

            if results:
                cache_file.write_text(
                    json.dumps([r.model_dump() for r in results], indent=2),
                    encoding="utf-8",
                )
                return results
    except Exception:
        pass

    for path in (cache_file, fallback_file):
        cached = _load_json_if_exists(path)
        if cached:
            return [PublicPostmortem(**item) for item in cached[:limit]]
    return []


async def fetch_public_logs(
    limit: int = 40,
    cache_dir: Path | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[str]:
    """Fetch real Linux/system error log lines from logpai/loghub on GitHub."""
    cache_root = cache_dir or DEFAULT_CACHE_DIR
    cache_root.mkdir(parents=True, exist_ok=True)
    cache_file = cache_root / "logs.json"
    fallback_file = cache_root / "logs_fallback.json"

    try:
        async with httpx.AsyncClient(
            timeout=15.0, headers=_github_headers(), transport=transport
        ) as client:
            resp = await client.get(LOGHUB_LINUX_RAW_URL)
            resp.raise_for_status()
            lines = [
                line.strip()
                for line in resp.text.splitlines()
                if line.strip() and ERROR_LINE_RE.search(line)
            ][:limit]

            if lines:
                cache_file.write_text(json.dumps(lines, indent=2), encoding="utf-8")
                return lines
    except Exception:
        pass

    for path in (cache_file, fallback_file):
        cached = _load_json_if_exists(path)
        if cached:
            return [str(line) for line in cached[:limit]]
    return []


async def _fetch_local_git_commits(repo_path: Path, limit: int) -> list[GitCommitDiff]:
    sep = "===COMMIT_END==="
    field_sep = "===FIELD==="
    fmt = f"%H{field_sep}%an{field_sep}%aI{field_sep}%s{field_sep}"
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-C",
        str(repo_path),
        "log",
        f"-n{limit}",
        f"--pretty=format:{fmt}",
        "-p",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(
            f"git log failed for {repo_path}: {stderr.decode('utf-8', errors='replace')}"
        )

    raw_text = stdout.decode("utf-8", errors="replace")
    commits: list[GitCommitDiff] = []
    # Split on SHA lines (40 hex chars followed by field_sep)
    chunks = re.split(r"(?m)^([0-9a-f]{40}===FIELD===)", raw_text)
    for idx in range(1, len(chunks), 2):
        block = chunks[idx] + (chunks[idx + 1] if idx + 1 < len(chunks) else "")
        parts = block.split(field_sep, 4)
        if len(parts) < 5:
            continue
        sha, author, ts, message, diff_body = parts
        commits.append(
            GitCommitDiff(
                sha=sha.strip()[:12],
                author=author.strip(),
                timestamp=ts.strip(),
                message=message.strip(),
                diff=diff_body.strip()[:4000] or "(no diff content)",
                repo=str(repo_path),
            )
        )
    _ = sep  # keep format readable
    return commits


async def fetch_repo_commits(
    repo_or_path: str,
    limit: int = 10,
    transport: httpx.AsyncBaseTransport | None = None,
) -> list[GitCommitDiff]:
    """Fetch recent commits & diffs from a local git repository or GitHub `owner/repo`."""
    candidate_path = Path(repo_or_path)
    if candidate_path.exists() and (candidate_path / ".git").exists():
        return await _fetch_local_git_commits(candidate_path, limit=limit)

    slug = repo_or_path.strip().strip("/")
    if "/" not in slug:
        raise ValueError(
            f"Expected a local git repo path or GitHub 'owner/repo' slug, got: {repo_or_path}"
        )

    url = f"https://api.github.com/repos/{slug}/commits?per_page={limit}"
    async with httpx.AsyncClient(
        timeout=15.0, headers=_github_headers(), transport=transport
    ) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        commit_list = resp.json()

        results: list[GitCommitDiff] = []
        for item in commit_list[:limit]:
            sha = str(item.get("sha", ""))
            commit_meta = item.get("commit", {})
            author_meta = commit_meta.get("author", {})
            diff_text = ""

            if sha:
                detail_resp = await client.get(
                    f"https://api.github.com/repos/{slug}/commits/{sha}"
                )
                if detail_resp.status_code == 200:
                    files = detail_resp.json().get("files", [])
                    patches = [
                        f"--- {f.get('filename')}\n{f.get('patch', '(binary or omitted)')}"
                        for f in files[:6]
                    ]
                    diff_text = "\n\n".join(patches)

            results.append(
                GitCommitDiff(
                    sha=sha[:12],
                    author=str(author_meta.get("name", "unknown")),
                    timestamp=str(author_meta.get("date", "")),
                    message=str(commit_meta.get("message", "")).splitlines()[0],
                    diff=(diff_text or "(no patch available)")[:4000],
                    repo=slug,
                )
            )
        return results
