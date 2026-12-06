#!/usr/bin/env python3
"""Clip discovered YouTube videos with a local Chopify checkout.

Chopify ships its own virtual environment (``<checkout>/.venv``) with
``opencv-python``, ``faster-whisper`` and the other runtime dependencies. Running
it with the system interpreter usually fails with ``ModuleNotFoundError: cv2``,
so this script resolves the checkout's venv Python automatically (override with
``--python``).

Without ``--execute`` the script only prints the discovered candidates and the
exact Chopify commands it would run. With ``--execute`` it renders clips into
``output_clips/<video_id>/`` and writes ``rendered_manifest.json``.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def write_json(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def resolve_chopify_python(chopify_path: Path, override: str | None) -> Path:
    """Return the interpreter that can actually import Chopify's dependencies."""
    if override:
        return Path(override).expanduser()
    for relative in (".venv/bin/python", ".venv/Scripts/python.exe"):
        candidate = chopify_path.parent / relative
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def chopify_env(args: argparse.Namespace) -> dict[str, str]:
    """Give Chopify's yt-dlp subprocess a repo-local config (IPv4 fix)."""
    env = os.environ.copy()
    if args.no_ytdlp_config:
        return env
    config = Path(args.ytdlp_config).expanduser()
    if not config.is_absolute():
        config = ROOT / config
    if (config / "yt-dlp" / "config").is_file():
        env["XDG_CONFIG_HOME"] = str(config)
    else:
        print(
            f"warning: no yt-dlp config at {config}/yt-dlp/config; "
            "downloads may hang on IPv6",
            file=sys.stderr,
        )
    return env


def build_command(
    python: Path,
    chopify_path: Path,
    url: str,
    workdir: Path,
    out_dir: Path,
    min_score: float,
    style: str,
    aspect: str | None,
    max_clips: int | None,
    extra_args: list[str],
) -> list[str]:
    command = [
        str(python),
        str(chopify_path),
        url,
        "--action",
        "all",
        "--workdir",
        str(workdir),
        "--out",
        str(out_dir),
        "--min-score",
        str(min_score),
        "--style",
        style,
        "--no-input",
    ]
    if aspect:
        command += ["--aspect", aspect]
    if max_clips:
        command += ["--max-clips", str(max_clips)]
    command += extra_args
    return command


def read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def collect_clips(out_dir: Path) -> list[dict]:
    """Read rendered MP4s plus Chopify's per-clip .meta.json sidecars."""
    clips: list[dict] = []
    if not out_dir.exists():
        return clips
    for video in sorted(out_dir.glob("*.mp4")):
        meta = read_json(video.with_suffix(".meta.json")) or {}
        start = meta.get("start")
        end = meta.get("end")
        clips.append(
            {
                "file": video.name,
                "path": str(video.resolve()),
                "title": meta.get("title"),
                "score": meta.get("score"),
                "start": start,
                "end": end,
                "duration": round(end - start, 2)
                if isinstance(start, (int, float)) and isinstance(end, (int, float))
                else None,
            }
        )
    return clips


def run_one(
    candidate: dict,
    args: argparse.Namespace,
    python: Path,
    manifest_path: Path,
    manifest: list[dict],
) -> dict:
    video_id = candidate["video_id"]
    workdir = Path(args.work_root) / video_id
    out_dir = Path(args.out_dir) / video_id
    command = build_command(
        python,
        Path(args.chopify_path),
        candidate["url"],
        workdir,
        out_dir,
        args.min_score,
        args.style,
        args.aspect,
        args.max_clips,
        args.extra_arg,
    )

    entry = {
        **candidate,
        "status": "planned",
        "project_dir": str(workdir),
        "output_dir": str(out_dir),
        "clips": [],
        "error": None,
    }

    if not args.execute:
        entry["command"] = shlex.join(command)
        return entry

    out_dir.mkdir(parents=True, exist_ok=True)
    print(f"\n=== {video_id}: {candidate.get('title', '')[:80]}")
    print(f"    {shlex.join(command)}", flush=True)
    try:
        proc = subprocess.run(command, check=False, env=chopify_env(args))
        returncode = proc.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        returncode = 1
        entry["error"] = str(exc)

    state = read_json(workdir / "project.json") or {}
    entry["status"] = state.get("status") or (
        "complete" if returncode == 0 else "failed"
    )
    if returncode != 0 and state.get("error"):
        entry["error"] = state["error"]
    elif returncode != 0:
        entry["error"] = f"chopify exited with code {returncode}"

    entry["clips"] = collect_clips(out_dir)
    if entry["clips"] and entry["status"] == "failed":
        entry["status"] = "partial"
    if returncode == 0 and not entry["clips"]:
        entry["status"] = "no_clips"
        entry["error"] = entry["error"] or (
            f"no clips reached --min-score {args.min_score}"
        )

    manifest.append(entry)
    write_json(manifest_path, manifest)
    return entry


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Clip candidate videos using a local Chopify checkout."
    )
    parser.add_argument("--candidates", default="candidates.json")
    parser.add_argument(
        "--chopify-path",
        required=True,
        help="Path to the Chopify checkout's chopify.py",
    )
    parser.add_argument(
        "--python",
        default=None,
        help="Interpreter to run Chopify with (default: <checkout>/.venv/bin/python)",
    )
    parser.add_argument("--work-root", default="work", help="Per-video work dirs")
    parser.add_argument("--out-dir", default="output_clips", help="Render output")
    parser.add_argument("--manifest", default="rendered_manifest.json")
    parser.add_argument("--min-score", type=float, default=8.0)
    parser.add_argument("--style", default="bold")
    parser.add_argument(
        "--aspect",
        choices=["16:9", "9:16", "1:1"],
        default="9:16",
        help="Output aspect ratio (default 9:16 for short-form)",
    )
    parser.add_argument(
        "--max-clips",
        type=int,
        default=3,
        help="Cap clips per source (default 3; 0 = no cap)",
    )
    parser.add_argument(
        "--extra-arg",
        action="append",
        default=[],
        help="Extra Chopify argument; repeat for multiple values",
    )
    parser.add_argument(
        "--ytdlp-config",
        default=str(ROOT / ".ytdlp-config"),
        help="Directory whose yt-dlp/config is used for Chopify downloads",
    )
    parser.add_argument(
        "--no-ytdlp-config",
        action="store_true",
        help="Do not override XDG_CONFIG_HOME for Chopify downloads",
    )
    parser.add_argument(
        "--execute", action="store_true", help="Actually run Chopify and render"
    )
    args = parser.parse_args()

    if args.max_clips and args.max_clips < 1:
        parser.error("--max-clips must be >= 1 (or 0 for no cap)")

    chopify_path = Path(args.chopify_path).expanduser().resolve()
    if not chopify_path.is_file():
        parser.error(f"chopify.py not found: {chopify_path}")

    python = resolve_chopify_python(chopify_path, args.python)
    if not python.is_file():
        parser.error(f"interpreter not found: {python}")

    candidates_path = Path(args.candidates)
    if not candidates_path.exists():
        parser.error(f"candidates file not found: {candidates_path}")
    candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
    if not isinstance(candidates, list):
        parser.error("candidates file must contain a JSON list")

    # De-duplicate by video id while preserving order.
    unique: list[dict] = []
    seen: set[str] = set()
    for candidate in candidates:
        video_id = candidate.get("video_id")
        if not video_id or video_id in seen:
            continue
        seen.add(video_id)
        unique.append(candidate)

    mode = "EXECUTE" if args.execute else "DRY RUN"
    print(f"[{mode}] {len(unique)} candidate(s)")
    print(f"[{mode}] Chopify: {chopify_path}")
    print(f"[{mode}] Python:   {python}")
    print(
        f"[{mode}] yt-dlp config: "
        f"{'disabled' if args.no_ytdlp_config else args.ytdlp_config}"
    )
    print(
        f"[{mode}] settings: min-score={args.min_score} style={args.style} "
        f"aspect={args.aspect} max-clips={args.max_clips or 'all'}"
    )

    if not args.execute:
        for index, candidate in enumerate(unique, start=1):
            entry = run_one(
                candidate,
                args,
                python,
                Path(args.manifest),
                [],
            )
            print(
                f"\n{index}. {candidate.get('title', '')[:80]}\n"
                f"   {candidate.get('url')}\n"
                f"   $ {entry['command']}"
            )
        print(
            f"\nDry run only. Re-run with --execute to render into {args.out_dir}/."
        )
        return 0

    manifest: list[dict] = []
    write_json(Path(args.manifest), manifest)
    for candidate in unique:
        run_one(candidate, args, python, Path(args.manifest), manifest)

    rendered = sum(len(item["clips"]) for item in manifest)
    failed = sum(item["status"] in {"failed", "partial"} for item in manifest)
    print(
        f"\nRendered {rendered} clip(s) from "
        f"{sum(bool(item['clips']) for item in manifest)}/{len(manifest)} video(s)."
    )
    if failed:
        print(f"{failed} video(s) failed or rendered partially.", file=sys.stderr)
    print(f"Manifest: {Path(args.manifest).resolve()}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
