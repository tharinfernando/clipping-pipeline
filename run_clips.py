#!/usr/bin/env python3
"""End-to-end discovery + Chopify clipping pipeline (no upload step).

    # 1. Inspect candidates and commands (safe, renders nothing)
    python run_clips.py --niche "ai automation" \
        --chopify-path /path/to/chopify/chopify.py

    # 2. Render after reviewing the plan
    python run_clips.py --niche "ai automation" \
        --chopify-path /path/to/chopify/chopify.py --execute

Rendered clips land in ``output_clips/<video_id>/`` and
``rendered_manifest.json`` records every source and clip.
"""

from __future__ import annotations

import argparse
import json
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def run(command: list[str]) -> None:
    print("$ " + shlex.join(command), flush=True)
    subprocess.run(command, check=True, cwd=ROOT)


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def print_candidates(candidates: list[dict]) -> None:
    if not candidates:
        return
    print(f"\nDiscovered {len(candidates)} candidate(s):")
    for index, candidate in enumerate(candidates, start=1):
        print(
            f"  {index}. {candidate.get('title', '')[:72]}\n"
            f"     {candidate.get('channel') or '?'} | "
            f"{candidate.get('views', 0):,} views | "
            f"engagement {candidate.get('engagement_rate', 0):.2%} | "
            f"{candidate.get('duration', '?')} | "
            f"{candidate.get('url')}"
        )


def update_processed(manifest_path: Path, processed_path: Path) -> None:
    if not manifest_path.exists():
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    done = {
        item["video_id"]
        for item in manifest
        if item.get("video_id") and item.get("clips")
    }
    existing: set[str] = set()
    if processed_path.exists():
        try:
            existing = set(json.loads(processed_path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, TypeError):
            existing = set()
    if done - existing:
        write_json(processed_path, sorted(existing | done))
        print(f"Updated {processed_path} with {len(done - existing)} video ID(s).")


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Find viral videos for a niche, then clip them with Chopify."
    )
    parser.add_argument("--niche", required=True, help="Search topic or niche")
    parser.add_argument(
        "--chopify-path",
        required=True,
        help="Path to the Chopify checkout's chopify.py",
    )
    parser.add_argument(
        "--days",
        type=int,
        default=0,
        help="Only keep videos from the last N days (0 = any)",
    )
    parser.add_argument("--max-results", type=int, default=2)
    parser.add_argument("--min-score", type=float, default=8.0)
    parser.add_argument("--style", default="bold")
    parser.add_argument(
        "--aspect", choices=["16:9", "9:16", "1:1"], default="9:16"
    )
    parser.add_argument(
        "--max-clips",
        type=int,
        default=3,
        help="Cap clips per source (default 3; 0 = no cap)",
    )
    parser.add_argument("--min-duration", type=int, default=60)
    parser.add_argument(
        "--max-duration",
        type=int,
        default=1800,
        help="Skip sources longer than this many seconds (default 1800)",
    )
    parser.add_argument(
        "--backend", choices=["auto", "api", "yt-dlp"], default="auto"
    )
    parser.add_argument("--work-root", default="work")
    parser.add_argument("--out-dir", default="output_clips")
    parser.add_argument("--candidates", default="candidates.json")
    parser.add_argument("--manifest", default="rendered_manifest.json")
    parser.add_argument("--processed", default="processed_ids.json")
    parser.add_argument(
        "--skip-discovery",
        action="store_true",
        help="Reuse an existing candidates file instead of searching",
    )
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Render clips (without it the pipeline only prints the plan)",
    )
    args = parser.parse_args()

    mode = "EXECUTE" if args.execute else "DRY RUN"
    print(f"=== {mode}: niche={args.niche!r} ===")

    candidates_path = ROOT / args.candidates
    if args.skip_discovery:
        if not candidates_path.exists():
            parser.error(
                f"--skip-discovery set but {candidates_path} does not exist"
            )
        print(f"Reusing {candidates_path}")
    else:
        print("\n=== Discovery ===")
        find_command = [
            sys.executable,
            str(ROOT / "scripts" / "find_viral.py"),
            "--niche",
            args.niche,
            "--days",
            str(args.days),
            "--max-results",
            str(args.max_results),
            "--min-duration",
            str(args.min_duration),
            "--max-duration",
            str(args.max_duration),
            "--backend",
            args.backend,
            "--processed",
            str(ROOT / args.processed),
            "--out",
            str(candidates_path),
            "--quiet",
        ]
        run(find_command)

    if not candidates_path.exists():
        print("No candidates file was produced.", file=sys.stderr)
        return 1
    candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
    print_candidates(candidates)
    if not candidates:
        print("Nothing to clip. Widen --days/--max-duration and try again.")
        return 0

    print("\n=== Clipping plan ===")
    clip_command = [
        sys.executable,
        str(ROOT / "scripts" / "clip_chopify.py"),
        "--candidates",
        str(candidates_path),
        "--chopify-path",
        str(Path(args.chopify_path).expanduser()),
        "--work-root",
        str(ROOT / args.work_root),
        "--out-dir",
        str(ROOT / args.out_dir),
        "--manifest",
        str(ROOT / args.manifest),
        "--min-score",
        str(args.min_score),
        "--style",
        args.style,
        "--aspect",
        args.aspect,
        "--max-clips",
        str(args.max_clips),
    ]
    if args.execute:
        clip_command.append("--execute")
    run(clip_command)

    if args.execute:
        update_processed(ROOT / args.manifest, ROOT / args.processed)
        print(f"\nClips: {ROOT / args.out_dir}")
        print(f"Manifest: {ROOT / args.manifest}")
    else:
        print(
            "\nDry run complete. Review the candidates and commands above, "
            "then re-run with --execute."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
