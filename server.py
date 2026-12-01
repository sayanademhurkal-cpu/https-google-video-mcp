"""
Google Video MCP: Gemini Omni Flash + Veo 3.1 adapter for Claude.

Uses Google's official Gemini API (the same models Google Flow runs on).
Google Flow itself has no public API, so this server talks to the models directly.

Environment variables:
  GEMINI_API_KEY   (required) key from https://aistudio.google.com/apikey (billing enabled)
  ACCESS_TOKEN     (required) a long random secret; the MCP URL becomes /mcp/<ACCESS_TOKEN>
  PUBLIC_BASE_URL  (required) the public https address of this server, e.g. https://my-app.onrender.com
  PORT             (optional) default 8000
  VIDEO_DIR        (optional) where finished videos are stored, default ./videos
"""

from __future__ import annotations

import base64
import os
import re
import threading
import time
import uuid
from pathlib import Path
from typing import Literal

import requests
import uvicorn
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse

from mcp.server.mcpserver import MCPServer

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
OMNI_MODEL = "gemini-omni-1.1-flash"
VEO_MODELS = {
    "lite": "veo-3.1-lite-generate-preview",
    "fast": "veo-3.1-fast-generate-preview",
    "standard": "veo-3.1-generate-preview",
}

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
ACCESS_TOKEN = os.environ.get("ACCESS_TOKEN", "")
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/")
PORT = int(os.environ.get("PORT", "8000"))
VIDEO_DIR = Path(os.environ.get("VIDEO_DIR", "./videos"))
VIDEO_DIR.mkdir(parents=True, exist_ok=True)

# In-memory job table. Jobs are lost on restart; finished videos stay on disk.
JOBS: dict[str, dict] = {}
JOBS_LOCK = threading.Lock()

mcp = MCPServer(
    name="google-video",
    instructions=(
        "Generates short videos with Google's Gemini Omni Flash and Veo 3.1 models. "
        "Generation runs in the background: start a job, then call check_video_job "
        "every 30-60 seconds until status is 'done', and give the user the video_url. "
        "Every generation spends the user's Google API credits, so never start the same "
        "request twice to retry; check the existing job instead. "
        "To edit or extend an Omni video, pass its interaction_id as previous_interaction_id."
    ),
)


# ---------------------------------------------------------------- helpers

def _headers() -> dict:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY is not set on the server.")
    return {"x-goog-api-key": GEMINI_API_KEY, "Content-Type": "application/json"}


def _set(job_id: str, **fields) -> None:
    with JOBS_LOCK:
        JOBS[job_id].update(fields, updated_at=time.time())


def _new_job(kind: str, prompt: str) -> str:
    job_id = uuid.uuid4().hex[:12]
    with JOBS_LOCK:
        JOBS[job_id] = {
            "job_id": job_id,
            "kind": kind,
            "prompt": prompt,
            "status": "running",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
    return job_id


def _save_video(data: bytes) -> str:
    name = f"{uuid.uuid4().hex}.mp4"  # unguessable file name
    (VIDEO_DIR / name).write_bytes(data)
    return f"{PUBLIC_BASE_URL}/files/{name}"


def _fetch_image(image_url: str) -> dict:
    r = requests.get(image_url, timeout=60)
    r.raise_for_status()
    mime = r.headers.get("Content-Type", "image/jpeg").split(";")[0]
    if not mime.startswith("image/"):
        raise ValueError(f"URL did not return an image (got {mime}).")
    return {"type": "image", "data": base64.b64encode(r.content).decode(), "mime_type": mime}


def _api_error(r: requests.Response) -> str:
    try:
        return r.json().get("error", {}).get("message", r.text)[:500]
    except ValueError:
        return r.text[:500]


# ---------------------------------------------------------------- workers

def _run_omni(job_id: str, body: dict) -> None:
    try:
        r = requests.post(f"{API_BASE}/interactions", headers=_headers(), json=body, timeout=900)
        if r.status_code != 200:
            raise RuntimeError(f"Omni API error {r.status_code}: {_api_error(r)}")
        data = r.json()
        video = None
        for step in data.get("steps", []):
            if step.get("type") != "model_output":
                continue
            for item in step.get("content", []):
                if item.get("type") == "video":
                    video = item
        if not video:
            raise RuntimeError("Omni returned no video (it may have been blocked by safety filters).")
        if video.get("data"):
            raw = base64.b64decode(video["data"])
        elif video.get("uri"):
            raw = _download_file_uri(video["uri"])
        else:
            raise RuntimeError("Omni video had neither data nor uri.")
        _set(job_id, status="done", video_url=_save_video(raw), interaction_id=data.get("id"))
    except Exception as e:  # noqa: BLE001
        _set(job_id, status="failed", error=str(e))


def _download_file_uri(uri: str) -> bytes:
    """Wait for a Files API file to become ACTIVE, then download it."""
    m = re.search(r"files/([A-Za-z0-9_-]+)", uri)
    if not m:
        r = requests.get(uri, headers=_headers(), timeout=300, allow_redirects=True)
        r.raise_for_status()
        return r.content
    file_id = m.group(1)
    for _ in range(120):
        meta = requests.get(f"{API_BASE}/files/{file_id}", headers=_headers(), timeout=60).json()
        state = meta.get("state")
        if state == "ACTIVE":
            break
        if state == "FAILED":
            raise RuntimeError("Google reported the video file as FAILED.")
        time.sleep(5)
    r = requests.get(f"{API_BASE}/files/{file_id}:download", params={"alt": "media"},
                     headers=_headers(), timeout=300, allow_redirects=True)
    r.raise_for_status()
    return r.content


def _run_veo(job_id: str, model: str, body: dict) -> None:
    try:
        r = requests.post(f"{API_BASE}/models/{model}:predictLongRunning",
                          headers=_headers(), json=body, timeout=120)
        if r.status_code != 200:
            raise RuntimeError(f"Veo API error {r.status_code}: {_api_error(r)}")
        op_name = r.json()["name"]
        _set(job_id, operation=op_name)
        deadline = time.time() + 20 * 60
        while time.time() < deadline:
            time.sleep(10)
            op = requests.get(f"{API_BASE}/{op_name}", headers=_headers(), timeout=60).json()
            if not op.get("done"):
                continue
            if "error" in op:
                raise RuntimeError(f"Veo failed: {op['error'].get('message', op['error'])}")
            samples = (op.get("response", {}).get("generateVideoResponse", {})
                       .get("generatedSamples", []))
            if not samples:
                raise RuntimeError("Veo returned no video (it may have been blocked by safety filters).")
            uri = samples[0]["video"]["uri"]
            v = requests.get(uri, headers=_headers(), timeout=300, allow_redirects=True)
            v.raise_for_status()
            _set(job_id, status="done", video_url=_save_video(v.content))
            return
        raise RuntimeError("Veo job timed out after 20 minutes.")
    except Exception as e:  # noqa: BLE001
        _set(job_id, status="failed", error=str(e))


# ---------------------------------------------------------------- tools

@mcp.tool(description=(
    "Start a Gemini Omni Flash video (3-10 s, 24 fps). Text-to-video, or image-to-video when "
    "image_urls are given (public image links, e.g. a character reference). To EDIT or EXTEND a "
    "previous Omni video, pass its interaction_id as previous_interaction_id and describe the change. "
    "Returns a job_id; poll check_video_job. Spends Google API credits."
))
def omni_generate_video(
    prompt: str,
    aspect_ratio: Literal["9:16", "16:9"] = "9:16",
    resolution: Literal["360p", "720p", "1080p", "4k"] = "720p",
    image_urls: list[str] | None = None,
    previous_interaction_id: str | None = None,
    task: Literal["text_to_video", "image_to_video", "reference_to_video", "edit", "extend"] | None = None,
) -> dict:
    if image_urls:
        inp: str | list = [_fetch_image(u) for u in image_urls[:3]]
        inp.append({"type": "text", "text": prompt})
    else:
        inp = prompt
    body: dict = {
        "model": OMNI_MODEL,
        "input": inp,
        "response_format": {"type": "video", "aspect_ratio": aspect_ratio, "resolution": resolution},
        "background": False,
        "stream": False,
        "store": True,  # needed so the video can be edited/extended in a later turn
    }
    if previous_interaction_id:
        body["previous_interaction_id"] = previous_interaction_id
    if task:
        body["generation_config"] = {"video_config": {"task": task}}
    job_id = _new_job("omni", prompt)
    threading.Thread(target=_run_omni, args=(job_id, body), daemon=True).start()
    return {"job_id": job_id, "status": "running", "next": "Call check_video_job in ~60 seconds."}


@mcp.tool(description=(
    "Start a Veo 3.1 text-to-video clip (4, 6 or 8 s, with native sound). quality: 'lite' "
    "(cheapest), 'fast', or 'standard' (best). 1080p and 4K require 8 seconds. Returns a job_id; "
    "poll check_video_job. Spends Google API credits."
))
def veo_generate_video(
    prompt: str,
    quality: Literal["lite", "fast", "standard"] = "fast",
    aspect_ratio: Literal["9:16", "16:9"] = "9:16",
    duration_seconds: Literal[4, 6, 8] = 8,
    resolution: Literal["720p", "1080p", "4K"] = "720p",
) -> dict:
    if resolution != "720p" and duration_seconds != 8:
        return {"error": "1080p and 4K need duration_seconds=8."}
    body = {
        "instances": [{"prompt": prompt}],
        "parameters": {
            "aspectRatio": aspect_ratio,
            "durationSeconds": str(duration_seconds),
            "resolution": resolution,
        },
    }
    job_id = _new_job(f"veo-{quality}", prompt)
    threading.Thread(target=_run_veo, args=(job_id, VEO_MODELS[quality], body), daemon=True).start()
    return {"job_id": job_id, "status": "running", "next": "Call check_video_job in ~60 seconds."}


@mcp.tool(description=(
    "Check a video job. status is 'running', 'done' (with video_url, and interaction_id for Omni "
    "videos that can be edited/extended) or 'failed' (with error). Free; does not start anything."
))
def check_video_job(job_id: str) -> dict:
    with JOBS_LOCK:
        job = JOBS.get(job_id)
        if not job:
            return {"error": f"No job {job_id}. Jobs are forgotten if the server restarts."}
        out = dict(job)
    out["elapsed_seconds"] = int(time.time() - out.pop("created_at"))
    out.pop("updated_at", None)
    return out


@mcp.tool(description="List recent video jobs (newest first) with their status and links. Free.")
def list_video_jobs(limit: int = 20) -> list[dict]:
    with JOBS_LOCK:
        jobs = sorted(JOBS.values(), key=lambda j: j["created_at"], reverse=True)[:limit]
        return [{k: v for k, v in j.items() if k not in ("created_at", "updated_at")} for j in jobs]


# ---------------------------------------------------------------- file + health routes

@mcp.custom_route("/files/{name}", methods=["GET"])
async def serve_file(request: Request):
    name = request.path_params["name"]
    if not re.fullmatch(r"[0-9a-f]{32}\.mp4", name):
        return PlainTextResponse("not found", status_code=404)
    path = VIDEO_DIR / name
    if not path.exists():
        return PlainTextResponse("not found", status_code=404)
    return FileResponse(path, media_type="video/mp4")


@mcp.custom_route("/health", methods=["GET"])
async def health(_: Request):
    return JSONResponse({"ok": True, "api_key_set": bool(GEMINI_API_KEY)})


def build_app():
    if len(ACCESS_TOKEN) < 24:
        raise SystemExit("Set ACCESS_TOKEN to a random secret of at least 24 characters.")
    return mcp.streamable_http_app(
        streamable_http_path=f"/mcp/{ACCESS_TOKEN}",
        host="0.0.0.0",
        stateless_http=True,
        json_response=True,
    )


if __name__ == "__main__":
    uvicorn.run(build_app(), host="0.0.0.0", port=PORT)
