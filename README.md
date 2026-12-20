# clipping-pipeline

End-to-end YouTube/local video discovery and short-form clipping pipeline powered by [Chopify](https://github.com/tharinfernando/chopify) (no auto-upload step).

## How It Works

1. **Discovery (`scripts/find_viral.py`)**
   Searches YouTube for recent, high-performing videos matching a niche/topic and ranks them by views and engagement rate.
   - Uses the **YouTube Data API v3** when `YOUTUBE_API_KEY` and `google-api-python-client` are available (`--backend api` or `auto`).
   - Falls back to local **`yt-dlp`** search (`ytsearch`) with parallel metadata fetching when no API key is configured.
   - Writes a candidate list to `candidates.json` (skipping IDs already in `processed_ids.json`).

2. **Clipping (`scripts/clip_chopify.py`)**
   Passes each candidate to a local Chopify checkout using its `.venv` Python interpreter (`<chopify-dir>/.venv/bin/python`) so `cv2`, `faster-whisper`, and `ffmpeg` resolve cleanly.
   - Forces IPv4 for Chopify's `yt-dlp` subprocesses via `.ytdlp-config/yt-dlp/config`.
   - Renders scored, captioned clips into `output_clips/<video_id>/` and records results in `rendered_manifest.json`.

3. **Orchestration (`run_clips.py`)**
   Runs discovery and clipping together. Runs in **dry-run mode** by default (prints candidates and exact Chopify commands) unless `--execute` is passed.

## Repository Layout

```text
clipping-pipeline/
├── run_clips.py              # End-to-end pipeline entrypoint
├── scripts/
│   ├── find_viral.py         # Candidate discovery (YouTube Data API / yt-dlp)
│   └── clip_chopify.py       # Chopify runner + manifest writer
├── .ytdlp-config/yt-dlp/
│   └── config                # Forces IPv4 + socket timeout for Chopify downloads
└── README.md
```

Generated artifacts (`candidates*.json`, `*manifest*.json`, `processed_ids.json`, `sources/`, `work/`, `output_clips/`) are gitignored so only pipeline code is tracked.

## Prerequisites

- Python 3.10+
- `yt-dlp` (for `--backend yt-dlp` / `auto` fallback)
- A local [Chopify](https://github.com/tharinfernando/chopify) checkout with its `.venv` installed (`ffmpeg`, `ffprobe`, `opencv-python`, `faster-whisper`)
- Optional: `YOUTUBE_API_KEY` and `google-api-python-client` for exact YouTube Data API v3 stats

## Usage

### 1. End-to-End Pipeline (`run_clips.py`)

Dry run first to inspect discovered candidates and planned Chopify commands:

```bash
python3 run_clips.py \
  --niche "ai coding" \
  --chopify-path /path/to/chopify/chopify.py
```

Render clips with `--execute`:

```bash
python3 run_clips.py \
  --niche "ai coding" \
  --chopify-path /path/to/chopify/chopify.py \
  --days 7 \
  --max-results 2 \
  --min-score 7.5 \
  --aspect 9:16 \
  --style bold \
  --max-clips 3 \
  --execute
```

### 2. Clipping Custom / Local Sources (`scripts/clip_chopify.py`)

If you already have local `.mp4` files or a custom `candidates.json` (for example, downloaded Twitch clips):

```bash
PATH="/path/to/chopify/.venv/bin:$PATH" python3 scripts/clip_chopify.py \
  --candidates candidates_custom.json \
  --chopify-path /path/to/chopify/chopify.py \
  --manifest rendered_manifest_custom.json \
  --min-score 4.0 \
  --style bold \
  --aspect 9:16 \
  --max-clips 1 \
  --extra-arg=--min-len --extra-arg=8 \
  --execute
```

### 3. Discovery Only (`scripts/find_viral.py`)

```bash
python3 scripts/find_viral.py \
  --niche "ai agents" \
  --days 14 \
  --max-results 5 \
  --out candidates.json
```

## Key Options

| Flag | Default | Description |
| --- | --- | --- |
| `--niche` | *(required)* | Search topic or niche |
| `--chopify-path` | *(required)* | Path to `chopify.py` |
| `--days` | `0` | Only keep videos from the last N days (`0` = any) |
| `--max-results` | `2` | Maximum candidate videos |
| `--min-duration` / `--max-duration` | `60` / `1800` | Source length bounds in seconds |
| `--min-score` | `8.0` | Minimum Chopify clip score |
| `--style` | `bold` | Chopify caption style |
| `--aspect` | `9:16` | Output aspect ratio (`16:9`, `9:16`, `1:1`) |
| `--max-clips` | `3` | Max rendered clips per source (`0` = no cap) |
| `--skip-discovery` | `false` | Reuse existing `--candidates` file |
| `--execute` | `false` | Actually render clips (omit for dry run) |
