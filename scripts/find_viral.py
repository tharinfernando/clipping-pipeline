#!/usr/bin/env python3
"""Find recent, high-performing YouTube videos for a niche.

Two discovery backends are supported:

* ``api``     - YouTube Data API v3 (needs ``YOUTUBE_API_KEY`` and
                ``google-api-python-client``). Gives exact view/engagement data.
* ``yt-dlp``  - local yt-dlp search. No API key required. Search results are
                sorted by upload date, then each candidate's metadata is fetched
                locally so views/engagement can still be ranked.

``auto`` (the default) uses the API when a key and client library are available
and otherwise falls back to yt-dlp.

The output is a JSON list of candidates consumed by ``clip_chopify.py``.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_DURATION_RE = re.compile(
    r"P(?:(?P<days>\d+)D)?T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?"
)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def parse_iso8601_duration(value: str) -> int:
    """Convert an ISO-8601 duration (``PT1H2M3S``) to whole seconds."""
    match = _DURATION_RE.fullmatch(value or "")
    if not match:
        return 0
    parts = match.groupdict()
    return int(
        float(parts["days"] or 0) * 86400
        + float(parts["hours"] or 0) * 3600
        + float(parts["minutes"] or 0) * 60
        + float(parts["seconds"] or 0)
    )


def format_duration(seconds: int | float | None) -> str:
    if not seconds:
        return "?"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def load_processed(path: Path) -> set[str]:
    if not path.exists():
        return set()
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, TypeError):
        print(f"warning: ignoring unreadable processed file {path}", file=sys.stderr)
        return set()


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def in_duration_range(seconds: int | None, min_s: int, max_s: int | None) -> bool:
    if not seconds:
        return True
    if min_s and seconds < min_s:
        return False
    if max_s and seconds > max_s:
        return False
    return True


def recent_enough(
    upload_date: str | None, timestamp: int | None, days: int
) -> bool:
    if days <= 0:
        return True
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    if timestamp:
        published = dt.datetime.fromtimestamp(timestamp, tz=dt.timezone.utc)
    elif upload_date and len(upload_date) == 8 and upload_date.isdigit():
        published = dt.datetime.strptime(upload_date, "%Y%m%d").replace(
            tzinfo=dt.timezone.utc
        )
    else:
        return True
    return published >= cutoff


# --------------------------------------------------------------------------- #
# YouTube Data API backend
# --------------------------------------------------------------------------- #
def discover_with_api(
    niche: str, days: int, max_results: int, min_s: int, max_s: int | None
) -> list[dict]:
    api_key = os.environ.get("YOUTUBE_API_KEY")
    if not api_key:
        raise RuntimeError("YOUTUBE_API_KEY is not set")
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:  # pragma: no cover - depends on local install
        raise RuntimeError(
            "google-api-python-client is not installed"
        ) from exc

    youtube = build("youtube", "v3", developerKey=api_key)
    search_args = {
        "q": niche,
        "part": "id,snippet",
        "type": "video",
        "order": "viewCount",
        "maxResults": min(max_results * 3, 50),
    }
    if days > 0:
        search_args["publishedAfter"] = (
            dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
        ).isoformat().replace("+00:00", "Z")

    search_res = youtube.search().list(**search_args).execute()
    video_ids = [
        item["id"]["videoId"]
        for item in search_res.get("items", [])
        if item.get("id", {}).get("videoId")
    ]
    if not video_ids:
        return []

    stats_res = (
        youtube.videos()
        .list(
            id=",".join(video_ids[:50]),
            part="snippet,statistics,contentDetails",
        )
        .execute()
    )

    candidates: list[dict] = []
    for item in stats_res.get("items", []):
        stats = item.get("statistics", {})
        snippet = item.get("snippet", {})
        views = int(stats.get("viewCount", 0) or 0)
        likes = int(stats.get("likeCount", 0) or 0)
        comments = int(stats.get("commentCount", 0) or 0)
        seconds = parse_iso8601_duration(
            item.get("contentDetails", {}).get("duration", "")
        )
        if not in_duration_range(seconds, min_s, max_s):
            continue
        candidates.append(
            {
                "video_id": item["id"],
                "url": f"https://www.youtube.com/watch?v={item['id']}",
                "title": snippet.get("title", ""),
                "channel": snippet.get("channelTitle", ""),
                "views": views,
                "likes": likes,
                "comments": comments,
                "engagement_rate": round((likes + comments) / views, 5)
                if views
                else 0.0,
                "duration": format_duration(seconds),
                "duration_seconds": seconds,
                "upload_date": (snippet.get("publishedAt") or "")[:10].replace("-", ""),
                "backend": "api",
            }
        )

    candidates.sort(key=lambda c: (c["views"], c["engagement_rate"]), reverse=True)
    return candidates[:max_results]


# --------------------------------------------------------------------------- #
# yt-dlp backend
# --------------------------------------------------------------------------- #
def _ytdlp_base(ipv4: bool, socket_timeout: int) -> list[str]:
    cmd = ["yt-dlp", "--no-warnings", "--socket-timeout", str(socket_timeout)]
    if ipv4:
        cmd.append("--force-ipv4")
    return cmd


def _run_ytdlp(cmd: list[str], timeout: int) -> dict | None:
    try:
        proc = subprocess.run(
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None


def _search_entries(
    niche: str, count: int, ipv4: bool, socket_timeout: int, timeout: int
) -> list[dict]:
    # ytsearch is the portable search prefix supported by yt-dlp builds.
    # Recency is enforced later from each video's upload_date metadata.
    query = f"ytsearch{count}:{niche}"
    cmd = _ytdlp_base(ipv4, socket_timeout) + ["--flat-playlist", "-J", query]
    data = _run_ytdlp(cmd, timeout)
    if not data:
        return []
    return data.get("entries") or []


def _fetch_metadata(
    url: str, ipv4: bool, socket_timeout: int, timeout: int
) -> dict | None:
    cmd = _ytdlp_base(ipv4, socket_timeout) + [
        "--skip-download",
        "--no-playlist",
        "-J",
        url,
    ]
    return _run_ytdlp(cmd, timeout)


def discover_with_ytdlp(
    niche: str,
    days: int,
    max_results: int,
    min_s: int,
    max_s: int | None,
    ipv4: bool,
    socket_timeout: int,
    timeout: int,
    workers: int,
) -> list[dict]:
    search_count = min(max(max_results * 4, 8), 30)
    entries = _search_entries(
        niche, search_count, ipv4, socket_timeout, timeout
    )

    shortlist: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        video_id = entry.get("id")
        if not video_id or video_id in seen:
            continue
        seen.add(video_id)
        seconds = entry.get("duration")
        if not in_duration_range(seconds, min_s, max_s):
            continue
        shortlist.append(
            {
                "video_id": video_id,
                "url": entry.get("url")
                or f"https://www.youtube.com/watch?v={video_id}",
                "title": entry.get("title") or "",
                "channel": entry.get("channel") or "",
                "views": 0,
                "likes": 0,
                "comments": 0,
                "engagement_rate": 0.0,
                "duration": format_duration(seconds),
                "duration_seconds": seconds or 0,
                "upload_date": "",
                "backend": "yt-dlp",
            }
        )

    # Fetch full metadata (views, likes, channel, upload date) in parallel.
    to_fetch = shortlist[: max(max_results * 3, max_results)]
    if to_fetch:
        with ThreadPoolExecutor(max_workers=max(1, min(workers, len(to_fetch)))) as pool:
            metas = list(
                pool.map(
                    lambda c: _fetch_metadata(
                        c["url"], ipv4, socket_timeout, timeout
                    ),
                    to_fetch,
                )
            )
        # YouTube sometimes throttles parallel requests; retry a few failures
        # one at a time so views/engagement are not silently lost.
        retries = 0
        for index, meta in enumerate(metas):
            if meta or retries >= 3:
                continue
            retries += 1
            metas[index] = _fetch_metadata(
                to_fetch[index]["url"], ipv4, socket_timeout, timeout
            )
        by_id = {c["video_id"]: c for c in shortlist}
        for candidate, meta in zip(to_fetch, metas):
            if not meta:
                continue
            target = by_id[candidate["video_id"]]
            target["title"] = meta.get("title") or target["title"]
            target["channel"] = meta.get("channel") or target["channel"]
            target["views"] = int(meta.get("view_count") or 0)
            target["likes"] = int(meta.get("like_count") or 0)
            target["comments"] = int(meta.get("comment_count") or 0)
            target["duration_seconds"] = int(
                meta.get("duration") or target["duration_seconds"] or 0
            )
            target["duration"] = format_duration(target["duration_seconds"])
            target["upload_date"] = meta.get("upload_date") or ""
            target["_timestamp"] = meta.get("timestamp")

    candidates: list[dict] = []
    for candidate in shortlist:
        timestamp = candidate.pop("_timestamp", None)
        if not recent_enough(candidate["upload_date"], timestamp, days):
            continue
        views = candidate["views"]
        candidate["engagement_rate"] = (
            round((candidate["likes"] + candidate["comments"]) / views, 5)
            if views
            else 0.0
        )
        candidates.append(candidate)

    candidates.sort(key=lambda c: (c["views"], c["engagement_rate"]), reverse=True)
    return candidates[:max_results]


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def discover(args: argparse.Namespace, processed: set[str]) -> list[dict]:
    backend = args.backend
    api_error: str | None = None

    if backend in {"auto", "api"}:
        try:
            candidates = discover_with_api(
                args.niche,
                args.days,
                args.max_results + len(processed),
                args.min_duration,
                args.max_duration,
            )
            candidates = [
                c for c in candidates if c["video_id"] not in processed
            ][: args.max_results]
            if candidates or backend == "api":
                return candidates
        except RuntimeError as exc:
            api_error = str(exc)
            if backend == "api":
                raise
            print(
                f"note: YouTube API backend unavailable ({api_error}); "
                "using yt-dlp",
                file=sys.stderr,
            )

    candidates = discover_with_ytdlp(
        args.niche,
        args.days,
        args.max_results + len(processed),
        args.min_duration,
        args.max_duration,
        args.ipv4,
        args.socket_timeout,
        args.timeout,
        args.workers,
    )
    return [c for c in candidates if c["video_id"] not in processed][
        : args.max_results
    ]


def print_table(candidates: list[dict], niche: str) -> None:
    print(f'Discovered {len(candidates)} candidate(s) for "{niche}".')
    for index, candidate in enumerate(candidates, start=1):
        print(
            f"  {index}. {candidate['title'][:72]}\n"
            f"     {candidate['channel'] or '?'} | "
            f"{candidate['views']:,} views | "
            f"engagement {candidate['engagement_rate']:.2%} | "
            f"{candidate['duration']} | "
            f"{candidate['url']}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find recent, high-performing YouTube videos for a niche."
    )
    parser.add_argument("--niche", required=True, help="Search topic or niche")
    parser.add_argument(
        "--days",
        type=int,
        default=0,
        help="Only keep videos from the last N days (0 = any)",
    )
    parser.add_argument(
        "--max-results", type=int, default=3, help="Max candidate videos"
    )
    parser.add_argument(
        "--min-duration",
        type=int,
        default=60,
        help="Minimum source length in seconds (default 60)",
    )
    parser.add_argument(
        "--max-duration",
        type=int,
        default=1800,
        help="Maximum source length in seconds (default 1800; 0 = no limit)",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "api", "yt-dlp"],
        default="auto",
        help="Discovery backend (default auto)",
    )
    parser.add_argument(
        "--processed",
        default="processed_ids.json",
        help="JSON file of video IDs to skip",
    )
    parser.add_argument("--out", default="candidates.json", help="Output JSON path")
    parser.add_argument(
        "--ipv4",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Force IPv4 for yt-dlp (default on)",
    )
    parser.add_argument(
        "--socket-timeout", type=int, default=10, help="yt-dlp socket timeout"
    )
    parser.add_argument(
        "--timeout", type=int, default=90, help="Per yt-dlp call timeout"
    )
    parser.add_argument(
        "--workers", type=int, default=4, help="Parallel metadata fetches"
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Do not print the candidate table"
    )
    args = parser.parse_args()

    if args.max_results < 1:
        parser.error("--max-results must be >= 1")
    if args.max_duration and args.max_duration < args.min_duration:
        parser.error("--max-duration must be >= --min-duration (or 0)")

    processed = load_processed(Path(args.processed))
    candidates = discover(args, processed)

    write_json(Path(args.out), candidates)
    if not args.quiet:
        print_table(candidates, args.niche)
        print(f"Wrote {Path(args.out)}")
    if candidates and args.days <= 0 and any(
        c.get("backend") == "yt-dlp" for c in candidates
    ):
        print(
            "note: yt-dlp backend ranks by views; pass --days N to restrict "
            "to recent uploads.",
            file=sys.stderr,
        )
    if not candidates:
        print(
            "No new candidates found. Try a wider --days, a higher "
            "--max-duration, or --backend yt-dlp.",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
