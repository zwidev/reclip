# VidResearch

A self-hosted video research tool built on the [ReClip](../README.md) architecture — download,
**time-clip**, and **transcribe** videos from YouTube, TikTok, Instagram, Twitter/X, and 1000+
other sites through a clean web UI.

![Python](https://img.shields.io/badge/python-3.8+-blue)
![License](https://img.shields.io/badge/license-MIT-green)

## Features

Everything ReClip does, plus:

- **Time clipping** — enter a start/end time per video (`90`, `1:30`, or `1:02:30`) and download
  only that section as MP4 or MP3. Cuts are keyframe-accurate
  (`yt-dlp --download-sections --force-keyframes-at-cuts`), so the clip starts exactly where you asked.
- **Transcription** — one click gets a timestamped transcript:
  1. Platform captions first (manual subs, then auto-generated) — instant and free.
  2. Optional local [faster-whisper](https://github.com/SYSTRAN/faster-whisper) fallback for videos
     with no captions — fully offline, no API key.
- **Clip-aware transcripts** — set a clip range before hitting Transcribe and you get only that
  section, with timestamps still relative to the original video.
- Transcript panel in the UI with **Copy**, **TXT**, and **SRT** export.
- Plus the ReClip baseline: bulk URLs, playlist expansion, quality picker, MP4/MP3, no build step.

## Quick Start

```bash
brew install yt-dlp ffmpeg    # or: apt install ffmpeg && pip install yt-dlp
cd vidresearch
./vidresearch.sh
```

Open **http://localhost:8898**.

Enable the Whisper fallback (for videos without captions):

```bash
WITH_WHISPER=1 ./vidresearch.sh      # first run only — installs faster-whisper into the venv
```

Or with Docker:

```bash
docker build -t vidresearch . && docker run -p 8898:8898 vidresearch
# with Whisper baked in:
docker build --build-arg WITH_WHISPER=1 -t vidresearch .
```

## Usage

1. Paste one or more video URLs and click **Fetch** (a `CC` badge means captions are available)
2. Optionally set a **Clip** range on any card — seconds (`90`), `MM:SS`, or `HH:MM:SS`; leave
   either side blank for "from the start" / "to the end"
3. **Download** grabs the clipped (or full) MP4/MP3
4. **Transcribe** produces a timestamped transcript of the clip (or the whole video) — copy it or
   export as TXT/SRT

## Configuration

| Env var | Default | Purpose |
|---|---|---|
| `PORT` | `8898` | HTTP port |
| `HOST` | `127.0.0.1` | Bind address (`0.0.0.0` in Docker via gunicorn) |
| `WHISPER_MODEL` | `base` | faster-whisper model size (`tiny`, `base`, `small`, `medium`, `large-v3`) |

## Stack

- **Backend:** Python + Flask, single file
- **Frontend:** Vanilla HTML/CSS/JS, single file, no build step
- **Engine:** [yt-dlp](https://github.com/yt-dlp/yt-dlp) + [ffmpeg](https://ffmpeg.org/)
- **Transcription:** platform captions via yt-dlp; optional [faster-whisper](https://github.com/SYSTRAN/faster-whisper)

## Disclaimer

This tool is intended for personal research use only. Please respect copyright laws and the terms
of service of the platforms you download from. The developers are not responsible for any misuse
of this tool.

## License

[MIT](../LICENSE)
