"""Automated tests for progressive HLS video generation, Gemini AI studio, and streaming pipeline."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from pipeline.gemini_pipeline import GeminiScriptGenerator, SceneSpec, render_ai_scene_video
from pipeline.mock_gen import FFMPEG_EXE, generate_mock_scene, get_ffmpeg_binary
from server.app import STORAGE_ROOT, app
from server.assembler import HlsAssembler


@pytest.fixture
def temp_dir():
    """Provides a clean temporary directory for test storage."""
    d = Path(tempfile.mkdtemp(prefix="firstframe_test_"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def test_ffmpeg_binary_resolved():
    """Verifies that a valid ffmpeg binary was detected or bundled."""
    bin_path = get_ffmpeg_binary()
    assert bin_path is not None
    assert Path(bin_path).exists() or shutil.which(bin_path) is not None


def test_mock_scene_generator(temp_dir):
    """Verifies mock scene generation creates a playable MP4."""
    scene_file = temp_dir / "scene_1.mp4"
    res = generate_mock_scene(
        scene_num=1,
        output_path=scene_file,
        duration=2,
        delay_sec=0.0,
    )
    assert res.exists()
    assert res.stat().st_size > 1000


def test_gemini_script_generator_fallback():
    """Verifies procedural fallback script generation returns valid structured scenes."""
    gen = GeminiScriptGenerator(api_key="")
    scenes = gen.generate_script(prompt="Cyberpunk Neo Tokyo", scene_count=3, style="Cyberpunk")
    assert len(scenes) == 3
    assert scenes[0].scene_num == 1
    assert scenes[0].title
    assert scenes[0].camera_motion in ["zoom_in", "zoom_out", "pan_left", "pan_right", "tilt_up"]


def test_render_ai_scene_video_with_ken_burns(temp_dir):
    """Verifies render_ai_scene_video generates a valid MP4 with 2.5D camera motion."""
    scene = SceneSpec(
        scene_num=1,
        title="Awakening Core",
        visual_description="A glowing energy sphere in a vast cavern",
        narrative_subtitle="The core awakens after eons of slumber",
        camera_motion="zoom_in",
        color_hex="#8B5CF6",
        bg_gradient="color=#8B5CF6@0.35",
    )
    out_mp4 = temp_dir / "gemini_scene_1.mp4"
    res = render_ai_scene_video(scene, output_path=out_mp4, duration=2)
    assert res.exists()
    assert res.stat().st_size > 1000


def test_hls_assembler_progressive_slicing(temp_dir):
    """Verifies HlsAssembler slices scenes, handles discontinuities, and finalizes playlist."""
    assembler = HlsAssembler(job_dir=temp_dir, target_segment_seconds=2.0)
    
    # 1. Generate Scene 1 and append
    scene1_mp4 = temp_dir / "raw_1.mp4"
    generate_mock_scene(scene_num=1, output_path=scene1_mp4, duration=4, delay_sec=0.0)
    segs1 = assembler.append_scene(scene1_mp4, scene_num=1)
    assert len(segs1) > 0
    assert (temp_dir / "seg" / segs1[0]).exists()

    content1 = assembler.get_playlist_content()
    assert "#EXTM3U" in content1
    assert "#EXT-X-PLAYLIST-TYPE:EVENT" in content1
    assert f"seg/{segs1[0]}" in content1
    assert "#EXT-X-ENDLIST" not in content1
    assert "#EXT-X-DISCONTINUITY" not in content1

    # 2. Generate Scene 2 and append (must trigger #EXT-X-DISCONTINUITY)
    scene2_mp4 = temp_dir / "raw_2.mp4"
    generate_mock_scene(scene_num=2, output_path=scene2_mp4, duration=4, delay_sec=0.0)
    segs2 = assembler.append_scene(scene2_mp4, scene_num=2)
    assert len(segs2) > 0

    content2 = assembler.get_playlist_content()
    assert "#EXT-X-DISCONTINUITY" in content2
    assert f"seg/{segs2[0]}" in content2

    # 3. Finalize playlist
    assembler.finalize()
    content3 = assembler.get_playlist_content()
    assert "#EXT-X-ENDLIST" in content3


def test_fastapi_job_creation_and_streaming():
    """Verifies FastAPI API endpoints: job creation, manifest holding pattern, and segments."""
    client = TestClient(app)

    # 1. Create a quick 2-scene job with zero delay for fast testing
    res = client.post("/api/jobs", json={"scene_count": 2, "scene_duration": 2, "delay_sec": 0.0})
    assert res.status_code == 200
    data = res.json()
    job_id = data["job_id"]
    stream_url = data["stream_url"]
    assert job_id.startswith("job_")

    # 2. Query the manifest with anti-404 holding pattern
    manifest_res = client.get(stream_url)
    assert manifest_res.status_code == 200
    assert "application/vnd.apple.mpegurl" in manifest_res.headers["content-type"]
    content = manifest_res.text
    assert "#EXTM3U" in content
    assert "seg/seg_00000.ts" in content

    # 3. Query the first segment
    seg_res = client.get(f"/stream/{job_id}/seg/seg_00000.ts")
    assert seg_res.status_code == 200
    assert seg_res.headers["content-type"] == "video/mp2t"
    assert "max-age=3600" in seg_res.headers["cache-control"]
    assert len(seg_res.content) > 1000


def test_gemini_mode_job_and_studio_endpoint():
    """Verifies /gemini UI and Gemini mode progressive generation."""
    client = TestClient(app)

    # 1. Test /gemini HTML endpoint
    ui_res = client.get("/gemini")
    assert ui_res.status_code == 200
    assert "GEMINI AI STUDIO" in ui_res.text

    # 2. Test creating a Gemini mode job
    res = client.post(
        "/api/jobs",
        json={
            "mode": "gemini",
            "prompt": "Exploration of a neon crystal cave",
            "style": "Cinematic Sci-Fi",
            "scene_count": 2,
            "scene_duration": 2,
            "delay_sec": 0.0,
        },
        headers={"X-Gemini-Key": "test_byok_key"},
    )
    assert res.status_code == 200
    data = res.json()
    assert data["mode"] == "gemini"

    # Manifest query holding pattern
    manifest = client.get(data["stream_url"])
    assert manifest.status_code == 200
    assert "#EXTM3U" in manifest.text


def test_invalid_segment_protection():
    """Verifies path traversal protection on segment endpoint."""
    client = TestClient(app)
    res = client.get("/stream/job_test/seg/../../etc/passwd")
    assert res.status_code in (400, 404)
