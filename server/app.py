"""FastAPI Video Streaming Server.

Orchestrates synthetic AI video generation, Gemini AI story decomposition, progressive HLS assembly,
anti-404 manifest holding, and SSE event telemetry.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from pipeline.gemini_pipeline import GeminiScriptGenerator, SceneSpec, render_ai_scene_video
from pipeline.mock_gen import generate_mock_scene
from server.assembler import HlsAssembler
from server.events import events_hub

WORKSPACE_ROOT = Path(__file__).resolve().parent.parent
configured_storage = os.getenv("HLS_STORAGE_ROOT")
if configured_storage:
    STORAGE_ROOT = Path(configured_storage)
elif os.name == "nt" and Path("O:/").exists():
    STORAGE_ROOT = Path("O:/firstframe_storage")
else:
    STORAGE_ROOT = WORKSPACE_ROOT / "data" / "hls_storage"

STORAGE_ROOT.mkdir(parents=True, exist_ok=True)

app = FastAPI(
    title="Generative Video Streaming MVP + Gemini AI Studio",
    description="Progressive HLS streaming engine with Gemini AI story generation & Ken Burns motion rendering",
    version="1.1.0",
)

# Enable CORS for browser players
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Active jobs registry
active_jobs: dict[str, dict] = {}


class CreateJobRequest(BaseModel):
    mode: str = Field(default="mock", description="'mock' for synthetic pattern or 'gemini' for AI script + Ken Burns")
    prompt: Optional[str] = Field(default="A futuristic neon cyber city in rain", description="Creative concept for Gemini AI")
    style: Optional[str] = Field(default="Cinematic Sci-Fi", description="Visual aesthetic style")
    scene_count: int = Field(default=3, ge=1, le=8, description="Total scenes to generate")
    scene_duration: int = Field(default=4, ge=2, le=30, description="Duration per scene in seconds")
    delay_sec: float = Field(default=2.0, ge=0.0, le=15.0, description="Simulated compute latency")
    gemini_api_key: Optional[str] = Field(default=None, description="Optional Google Gemini API Key (BYOK)")


async def run_pipeline_task(
    job_id: str,
    mode: str = "mock",
    prompt: str = "Cyberpunk Neo-Tokyo",
    style: str = "Cinematic Sci-Fi",
    scene_count: int = 3,
    scene_duration: int = 4,
    delay_sec: float = 2.0,
    gemini_api_key: Optional[str] = None,
) -> None:
    """Orchestrates generation and progressive assembly in background threads."""
    job_dir = STORAGE_ROOT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    assembler = HlsAssembler(job_dir, target_segment_seconds=2.0)
    active_jobs[job_id]["status"] = "rendering"
    active_jobs[job_id]["assembler"] = assembler

    await events_hub.publish(
        job_id,
        "job_started",
        {
            "job_id": job_id,
            "mode": mode,
            "prompt": prompt,
            "scene_count": scene_count,
            "scene_duration": scene_duration,
            "delay_sec": delay_sec,
        },
    )

    try:
        scenes: list[SceneSpec] = []
        if mode == "gemini":
            # Decompose script with Gemini API or procedural fallback
            generator = GeminiScriptGenerator(api_key=gemini_api_key)
            scenes = await asyncio.to_thread(
                generator.generate_script,
                prompt=prompt,
                scene_count=scene_count,
                style=style,
            )

            await events_hub.publish(
                job_id,
                "gemini_script_generated",
                {
                    "job_id": job_id,
                    "prompt": prompt,
                    "style": style,
                    "scenes": [
                        {
                            "scene_num": s.scene_num,
                            "title": s.title,
                            "visual_description": s.visual_description,
                            "narrative_subtitle": s.narrative_subtitle,
                            "camera_motion": s.camera_motion,
                            "color_hex": s.color_hex,
                        }
                        for s in scenes
                    ],
                },
            )

        for n in range(1, scene_count + 1):
            active_jobs[job_id]["current_scene"] = n
            scene_spec = scenes[n - 1] if (mode == "gemini" and n <= len(scenes)) else None

            await events_hub.publish(
                job_id,
                "scene_started",
                {
                    "job_id": job_id,
                    "scene_num": n,
                    "total_scenes": scene_count,
                    "title": scene_spec.title if scene_spec else f"Scene {n}",
                    "motion": scene_spec.camera_motion if scene_spec else "Standard Keyframe",
                },
            )

            scene_mp4 = job_dir / f"raw_scene_{n}.mp4"

            if mode == "gemini" and scene_spec:
                # Optional artificial compute delay if configured
                if delay_sec > 0:
                    await asyncio.sleep(delay_sec)

                # Render with Ken Burns 2.5D Motion Engine
                await asyncio.to_thread(
                    render_ai_scene_video,
                    scene=scene_spec,
                    output_path=scene_mp4,
                    duration=scene_duration,
                )
            else:
                # Mock generator
                await asyncio.to_thread(
                    generate_mock_scene,
                    scene_num=n,
                    output_path=scene_mp4,
                    duration=scene_duration,
                    delay_sec=delay_sec,
                )

            await events_hub.publish(
                job_id,
                "scene_rendered",
                {
                    "job_id": job_id,
                    "scene_num": n,
                    "title": scene_spec.title if scene_spec else f"Scene {n}",
                    "mp4_path": str(scene_mp4.name),
                },
            )

            # Slices into ~2s .ts chunks and appends #EXT-X-DISCONTINUITY
            new_segments = await asyncio.to_thread(assembler.append_scene, scene_mp4, n)

            active_jobs[job_id]["total_segments"] = len(assembler.playlist_segments)
            await events_hub.publish(
                job_id,
                "segment_sliced",
                {
                    "job_id": job_id,
                    "scene_num": n,
                    "new_segments": new_segments,
                    "total_segments": len(assembler.playlist_segments),
                    "discontinuity_inserted": (n > 1),
                },
            )

        # Finalize playlist with #EXT-X-ENDLIST
        await asyncio.to_thread(assembler.finalize)
        active_jobs[job_id]["status"] = "completed"

        await events_hub.publish(
            job_id,
            "job_completed",
            {
                "job_id": job_id,
                "total_scenes": scene_count,
                "total_segments": len(assembler.playlist_segments),
                "stream_url": f"/stream/{job_id}/index.m3u8",
            },
        )

    except Exception as exc:
        active_jobs[job_id]["status"] = "failed"
        active_jobs[job_id]["error"] = str(exc)
        await events_hub.publish(job_id, "job_failed", {"job_id": job_id, "error": str(exc)})


@app.post("/api/jobs")
async def create_job(
    req: CreateJobRequest,
    background_tasks: BackgroundTasks,
    x_gemini_key: Optional[str] = Header(default=None, alias="X-Gemini-Key"),
) -> dict:
    """Initiates a progressive video generation job."""
    job_id = f"job_{uuid.uuid4().hex[:8]}"
    active_jobs[job_id] = {
        "job_id": job_id,
        "status": "queued",
        "mode": req.mode,
        "scene_count": req.scene_count,
        "current_scene": 0,
        "total_segments": 0,
    }

    # Resolve API Key from request body or header (BYOK pattern)
    resolved_key = (req.gemini_api_key or x_gemini_key or os.getenv("GEMINI_API_KEY", "")).strip()

    background_tasks.add_task(
        run_pipeline_task,
        job_id=job_id,
        mode=req.mode,
        prompt=req.prompt or "A cinematic journey through futuristic worlds",
        style=req.style or "Cinematic Sci-Fi",
        scene_count=req.scene_count,
        scene_duration=req.scene_duration,
        delay_sec=req.delay_sec,
        gemini_api_key=resolved_key or None,
    )

    return {
        "job_id": job_id,
        "mode": req.mode,
        "stream_url": f"/stream/{job_id}/index.m3u8",
        "events_url": f"/api/jobs/{job_id}/events",
        "status": "queued",
    }


@app.get("/stream/{job_id}/index.m3u8")
async def get_playlist(job_id: str):
    """Serves the progressive HLS EVENT playlist with anti-404 holding pattern.

    Holds connection up to 30 seconds to allow Gemini API decomposition and
    Scene 1 video rendering before serving the first segment manifest to hls.js.
    """
    playlist = STORAGE_ROOT / job_id / "index.m3u8"

    # Async holding pattern: poll up to 150 times (30 seconds max)
    for _ in range(150):
        # Fast fail if job errored out
        if job_id in active_jobs and active_jobs[job_id].get("status") == "failed":
            err_msg = active_jobs[job_id].get("error", "Job failed during rendering")
            raise HTTPException(status_code=500, detail=f"Generation failed: {err_msg}")

        if playlist.exists() and playlist.stat().st_size > 0:
            content = playlist.read_text(encoding="utf-8")
            if "#EXTINF:" in content or "#EXT-X-ENDLIST" in content:
                return FileResponse(
                    playlist,
                    media_type="application/vnd.apple.mpegurl",
                    headers={
                        "Cache-Control": "no-cache, no-store, must-revalidate",
                        "Pragma": "no-cache",
                        "Expires": "0",
                        "Access-Control-Allow-Origin": "*",
                    },
                )
        await asyncio.sleep(0.2)

    raise HTTPException(status_code=404, detail="Playlist not ready (timeout waiting for first segment)")


@app.get("/stream/{job_id}/seg/{filename}")
async def get_segment(job_id: str, filename: str):
    """Serves immutable MPEG-TS video chunks with caching headers."""
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,64}\.ts", filename):
        raise HTTPException(status_code=400, detail="Invalid segment filename")

    seg = STORAGE_ROOT / job_id / "seg" / filename

    for _ in range(10):
        if seg.exists() and seg.stat().st_size > 0:
            return FileResponse(
                seg,
                media_type="video/mp2t",
                headers={
                    "Cache-Control": "public, max-age=3600, immutable",
                    "Access-Control-Allow-Origin": "*",
                },
            )
        await asyncio.sleep(0.1)

    raise HTTPException(status_code=404, detail="Segment not found")


@app.get("/api/jobs/{job_id}/events")
async def get_job_events(job_id: str) -> EventSourceResponse:
    """Streams real-time Server-Sent Events for job timeline progress."""
    return EventSourceResponse(events_hub.subscribe(job_id))


@app.get("/api/jobs/{job_id}/status")
async def get_job_status(job_id: str) -> dict:
    """Returns the current state of a video job."""
    if job_id not in active_jobs:
        raise HTTPException(status_code=404, detail="Job not found")
    info = active_jobs[job_id]
    return {
        "job_id": job_id,
        "status": info.get("status"),
        "mode": info.get("mode", "mock"),
        "scene_count": info.get("scene_count"),
        "current_scene": info.get("current_scene", 0),
        "total_segments": info.get("total_segments", 0),
    }


# Mount static web directory
WEB_DIR = WORKSPACE_ROOT / "web"
if WEB_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")


@app.get("/", response_class=HTMLResponse)
async def serve_index():
    """Serves the benchmark/mock test player UI."""
    index_file = WEB_DIR / "index.html"
    if index_file.exists():
        return HTMLResponse(content=index_file.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>FirstFrame MVP Server Running</h1>")


@app.get("/gemini", response_class=HTMLResponse)
@app.get("/studio", response_class=HTMLResponse)
async def serve_gemini():
    """Serves the Gemini AI Studio UI."""
    gemini_file = WEB_DIR / "gemini.html"
    if gemini_file.exists():
        return HTMLResponse(content=gemini_file.read_text(encoding="utf-8"))
    return HTMLResponse(content="<h1>Gemini AI Studio</h1>")
