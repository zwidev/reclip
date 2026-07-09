import os
import re
import uuid
import glob
import json
import subprocess
import threading
from flask import Flask, request, jsonify, send_file, render_template, Response

app = Flask(__name__)
DOWNLOAD_DIR = os.path.join(os.path.dirname(__file__), "downloads")
TRANSCRIPT_DIR = os.path.join(os.path.dirname(__file__), "transcripts")
os.makedirs(DOWNLOAD_DIR, exist_ok=True)
os.makedirs(TRANSCRIPT_DIR, exist_ok=True)

# Whisper fallback is optional — only used when a video has no captions.
try:
    from faster_whisper import WhisperModel
    WHISPER_AVAILABLE = True
except ImportError:
    WHISPER_AVAILABLE = False

WHISPER_MODEL_SIZE = os.environ.get("WHISPER_MODEL", "base")
_whisper_model = None
_whisper_lock = threading.Lock()

jobs = {}


def get_whisper():
    global _whisper_model
    with _whisper_lock:
        if _whisper_model is None:
            _whisper_model = WhisperModel(WHISPER_MODEL_SIZE, compute_type="int8")
        return _whisper_model


def parse_timestamp(value):
    """Accept seconds, MM:SS, or HH:MM:SS. Returns float seconds or None."""
    if value is None:
        return None
    value = str(value).strip()
    if not value:
        return None
    if not re.fullmatch(r"(\d+:)?\d{1,2}:\d{1,2}(\.\d+)?|\d+(\.\d+)?", value):
        raise ValueError(f"Invalid timestamp: {value}")
    parts = value.split(":")
    seconds = 0.0
    for p in parts:
        seconds = seconds * 60 + float(p)
    return seconds


def fmt_timestamp(seconds, srt=False):
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    if srt:
        ms = int(round((s - int(s)) * 1000))
        return f"{h:02d}:{m:02d}:{int(s):02d},{ms:03d}"
    if h:
        return f"{h}:{m:02d}:{int(s):02d}"
    return f"{m}:{int(s):02d}"


def clip_section_args(start, end):
    if start is None and end is None:
        return []
    section = f"*{start if start is not None else 0}-{end if end is not None else 'inf'}"
    # --force-keyframes-at-cuts re-encodes around the cut points so the clip
    # starts exactly where requested instead of at the previous keyframe.
    return ["--download-sections", section, "--force-keyframes-at-cuts"]


def run_download(job_id, url, format_choice, format_id, start, end):
    job = jobs[job_id]
    out_template = os.path.join(DOWNLOAD_DIR, f"{job_id}.%(ext)s")

    cmd = ["yt-dlp", "--no-playlist", "-o", out_template]
    cmd += clip_section_args(start, end)

    if format_choice == "audio":
        cmd += ["-x", "--audio-format", "mp3"]
    elif format_id:
        cmd += ["-f", f"{format_id}+bestaudio/best", "--merge-output-format", "mp4"]
    else:
        cmd += ["-f", "bestvideo+bestaudio/best", "--merge-output-format", "mp4"]

    cmd.append(url)

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        if result.returncode != 0:
            job["status"] = "error"
            job["error"] = result.stderr.strip().split("\n")[-1]
            return

        files = glob.glob(os.path.join(DOWNLOAD_DIR, f"{job_id}.*"))
        if not files:
            job["status"] = "error"
            job["error"] = "Download completed but no file was found"
            return

        if format_choice == "audio":
            target = [f for f in files if f.endswith(".mp3")]
            chosen = target[0] if target else files[0]
        else:
            target = [f for f in files if f.endswith(".mp4")]
            chosen = target[0] if target else files[0]

        for f in files:
            if f != chosen:
                try:
                    os.remove(f)
                except OSError:
                    pass

        job["status"] = "done"
        job["file"] = chosen
        ext = os.path.splitext(chosen)[1]
        title = job.get("title", "").strip()
        if start is not None or end is not None:
            title = f"{title} [{fmt_timestamp(start or 0)}-{fmt_timestamp(end) if end is not None else 'end'}]"
        if title:
            safe_title = "".join(c for c in title if c not in r'\/:*?"<>|').strip()[:100].strip()
            job["filename"] = f"{safe_title}{ext}" if safe_title else os.path.basename(chosen)
        else:
            job["filename"] = os.path.basename(chosen)
    except subprocess.TimeoutExpired:
        job["status"] = "error"
        job["error"] = "Download timed out (10 min limit)"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)


def parse_json3(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    segments = []
    for event in data.get("events", []):
        text = "".join(seg.get("utf8", "") for seg in event.get("segs", [])).strip()
        if not text or "tStartMs" not in event:
            continue
        start = event["tStartMs"] / 1000.0
        end = start + event.get("dDurationMs", 0) / 1000.0
        segments.append({"start": start, "end": end, "text": text})
    return segments


VTT_CUE_RE = re.compile(
    r"(\d{1,2}:)?\d{1,2}:\d{2}\.\d{3}\s+-->\s+(\d{1,2}:)?\d{1,2}:\d{2}\.\d{3}"
)


def parse_vtt(path):
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    segments = []
    i = 0
    while i < len(lines):
        if VTT_CUE_RE.match(lines[i].strip()):
            times = lines[i].split("-->")
            start = parse_timestamp(times[0].strip().split()[0])
            end = parse_timestamp(times[1].strip().split()[0])
            i += 1
            text_lines = []
            while i < len(lines) and lines[i].strip():
                # Strip inline word-timing tags from auto captions
                text_lines.append(re.sub(r"<[^>]+>", "", lines[i]).strip())
                i += 1
            text = " ".join(t for t in text_lines if t).strip()
            # Auto captions repeat the previous line in each cue — drop dupes
            if text and (not segments or segments[-1]["text"] != text):
                segments.append({"start": start, "end": end, "text": text})
        i += 1
    return segments


def fetch_subtitles(job_id, url):
    """Try to fetch platform captions via yt-dlp. Returns segments or None."""
    out_template = os.path.join(TRANSCRIPT_DIR, f"{job_id}.%(ext)s")
    cmd = [
        "yt-dlp", "--no-playlist", "--skip-download",
        "--write-subs", "--write-auto-subs",
        "--sub-langs", "en.*,en,-live_chat",
        "--sub-format", "json3/vtt/best",
        "-o", out_template, url,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        return None
    files = sorted(glob.glob(os.path.join(TRANSCRIPT_DIR, f"{job_id}.*")))
    try:
        for f in files:
            if f.endswith(".json3"):
                return parse_json3(f) or None
        for f in files:
            if f.endswith(".vtt"):
                return parse_vtt(f) or None
        return None
    finally:
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass


def whisper_transcribe(job_id, url, start, end):
    """Download the audio (clipped if requested) and transcribe locally."""
    out_template = os.path.join(TRANSCRIPT_DIR, f"{job_id}-audio.%(ext)s")
    cmd = ["yt-dlp", "--no-playlist", "-x", "--audio-format", "mp3",
           "-o", out_template]
    cmd += clip_section_args(start, end)
    cmd.append(url)
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip().split("\n")[-1])
    files = glob.glob(os.path.join(TRANSCRIPT_DIR, f"{job_id}-audio.*"))
    if not files:
        raise RuntimeError("Audio download for transcription produced no file")
    audio = files[0]
    try:
        model = get_whisper()
        raw_segments, _info = model.transcribe(audio)
        offset = start or 0 if (start is not None or end is not None) else 0
        segments = []
        for seg in raw_segments:
            text = seg.text.strip()
            if text:
                # Whisper timestamps are relative to the clipped audio —
                # shift them back to positions in the original video.
                segments.append({
                    "start": seg.start + offset,
                    "end": seg.end + offset,
                    "text": text,
                })
        return segments
    finally:
        for f in files:
            try:
                os.remove(f)
            except OSError:
                pass


def run_transcribe(job_id, url, start, end):
    job = jobs[job_id]
    try:
        segments = fetch_subtitles(job_id, url)
        source = "captions"
        if segments:
            if start is not None or end is not None:
                lo = start if start is not None else 0
                hi = end if end is not None else float("inf")
                segments = [s for s in segments if s["end"] > lo and s["start"] < hi]
        elif WHISPER_AVAILABLE:
            segments = whisper_transcribe(job_id, url, start, end)
            source = "whisper"
        else:
            job["status"] = "error"
            job["error"] = ("No captions available for this video. Install "
                            "faster-whisper (pip install faster-whisper) to "
                            "enable local speech-to-text.")
            return

        if not segments:
            job["status"] = "error"
            job["error"] = "No speech found in the selected range"
            return

        job["segments"] = segments
        job["source"] = source
        job["status"] = "done"
    except subprocess.TimeoutExpired:
        job["status"] = "error"
        job["error"] = "Transcription timed out"
    except Exception as e:
        job["status"] = "error"
        job["error"] = str(e)


@app.route("/")
def index():
    return render_template("index.html", whisper=WHISPER_AVAILABLE)


@app.route("/api/info", methods=["POST"])
def get_info():
    data = request.json
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    cmd = ["yt-dlp", "--no-playlist", "-j", url]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            return jsonify({"error": result.stderr.strip().split("\n")[-1]}), 400

        info = json.loads(result.stdout)

        best_by_height = {}
        for f in info.get("formats", []):
            height = f.get("height")
            if height and f.get("vcodec", "none") != "none":
                tbr = f.get("tbr") or 0
                if height not in best_by_height or tbr > (best_by_height[height].get("tbr") or 0):
                    best_by_height[height] = f

        formats = []
        for height, f in best_by_height.items():
            formats.append({
                "id": f["format_id"],
                "label": f"{height}p",
                "height": height,
            })
        formats.sort(key=lambda x: x["height"], reverse=True)

        has_subs = bool(info.get("subtitles")) or bool(info.get("automatic_captions"))

        return jsonify({
            "title": info.get("title", ""),
            "thumbnail": info.get("thumbnail", ""),
            "duration": info.get("duration"),
            "uploader": info.get("uploader", ""),
            "formats": formats,
            "has_subtitles": has_subs,
        })
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Timed out fetching video info"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 400


@app.route("/api/playlist", methods=["POST"])
def get_playlist_info():
    data = request.json
    url = data.get("url", "").strip()
    if not url:
        return jsonify({"error": "No URL provided"}), 400

    cmd = ["yt-dlp", "--flat-playlist", "-J", url]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if result.returncode != 0:
            return jsonify({"error": result.stderr.strip().split("\n")[-1]}), 400

        info = json.loads(result.stdout)
        entries = info.get("entries", [])
        urls = [entry.get("url") for entry in entries if entry.get("url")]
        return jsonify({"urls": urls})
    except subprocess.TimeoutExpired:
        return jsonify({"error": "Timed out fetching playlist info"}), 400
    except Exception as e:
        return jsonify({"error": str(e)}), 400


def parse_clip_range(data):
    start = parse_timestamp(data.get("start"))
    end = parse_timestamp(data.get("end"))
    if start is not None and end is not None and end <= start:
        raise ValueError("Clip end must be after clip start")
    return start, end


@app.route("/api/download", methods=["POST"])
def start_download():
    data = request.json
    url = data.get("url", "").strip()
    format_choice = data.get("format", "video")
    format_id = data.get("format_id")
    title = data.get("title", "")

    if not url:
        return jsonify({"error": "No URL provided"}), 400
    try:
        start, end = parse_clip_range(data)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {"status": "downloading", "url": url, "title": title, "type": "download"}

    thread = threading.Thread(target=run_download,
                              args=(job_id, url, format_choice, format_id, start, end))
    thread.daemon = True
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/transcribe", methods=["POST"])
def start_transcribe():
    data = request.json
    url = data.get("url", "").strip()
    title = data.get("title", "")

    if not url:
        return jsonify({"error": "No URL provided"}), 400
    try:
        start, end = parse_clip_range(data)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {"status": "transcribing", "url": url, "title": title, "type": "transcribe"}

    thread = threading.Thread(target=run_transcribe, args=(job_id, url, start, end))
    thread.daemon = True
    thread.start()

    return jsonify({"job_id": job_id})


@app.route("/api/status/<job_id>")
def check_status(job_id):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job not found"}), 404
    payload = {
        "status": job["status"],
        "error": job.get("error"),
        "filename": job.get("filename"),
    }
    if job.get("type") == "transcribe" and job["status"] == "done":
        payload["segments"] = job["segments"]
        payload["source"] = job["source"]
    return jsonify(payload)


@app.route("/api/file/<job_id>")
def download_file(job_id):
    job = jobs.get(job_id)
    if not job or job["status"] != "done" or job.get("type") != "download":
        return jsonify({"error": "File not ready"}), 404
    return send_file(job["file"], as_attachment=True, download_name=job["filename"])


@app.route("/api/transcript/<job_id>")
def download_transcript(job_id):
    job = jobs.get(job_id)
    if not job or job["status"] != "done" or job.get("type") != "transcribe":
        return jsonify({"error": "Transcript not ready"}), 404

    fmt = request.args.get("fmt", "txt")
    segments = job["segments"]
    title = job.get("title", "").strip() or "transcript"
    safe_title = "".join(c for c in title if c not in r'\/:*?"<>|').strip()[:100] or "transcript"

    if fmt == "srt":
        blocks = []
        for i, s in enumerate(segments, 1):
            blocks.append(f"{i}\n{fmt_timestamp(s['start'], srt=True)} --> "
                          f"{fmt_timestamp(s['end'], srt=True)}\n{s['text']}\n")
        body, ext, mime = "\n".join(blocks), "srt", "application/x-subrip"
    else:
        lines = [f"[{fmt_timestamp(s['start'])}] {s['text']}" for s in segments]
        body, ext, mime = "\n".join(lines) + "\n", "txt", "text/plain"

    return Response(
        body,
        mimetype=mime,
        headers={"Content-Disposition": f'attachment; filename="{safe_title}.{ext}"'},
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8898))
    host = os.environ.get("HOST", "127.0.0.1")
    app.run(host=host, port=port)
