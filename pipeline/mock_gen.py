"""Synthetic Media Generator.

Simulates an AI video diffusion model generating scene MP4s with artificial delays.
Produces canonical 1280x720 24fps MP4s with scene watermarks and silent stereo audio tracks.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path

# Resolve FFmpeg executable
def get_ffmpeg_binary() -> str:
    """Finds system ffmpeg or falls back to imageio_ffmpeg bundled binary."""
    # Check if ffmpeg is on system PATH
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


FFMPEG_EXE = get_ffmpeg_binary()


def generate_mock_scene(
    scene_num: int,
    output_path: Path | str,
    duration: int = 4,
    delay_sec: float = 3.0,
) -> Path:
    """Simulates a slow generative AI video model producing an MP4 scene.

    Args:
        scene_num: Number identifier of the scene (e.g. 1, 2, 3).
        output_path: File destination for the rendered MP4.
        duration: Duration of the generated scene in seconds.
        delay_sec: Artificial delay in seconds simulating AI compute latency.

    Returns:
        Path to the generated scene MP4.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    if delay_sec > 0:
        time.sleep(delay_sec)

    # Palette colors for distinct visual scene changes
    colors = ["#3B82F6", "#10B981", "#8B5CF6", "#F59E0B", "#EF4444", "#06B6D4"]
    bg_color = colors[(scene_num - 1) % len(colors)]

    # Draw colored background with test pattern and scene text watermark
    # Also include silent stereo AAC audio so player audio decoder never starves or glitches
    filter_graph = (
        f"testsrc2=size=1280x720:rate=24:duration={duration},"
        f"drawbox=x=40:y=40:w=1200:h=640:color={bg_color}@0.35:t=fill,"
        f"drawtext=text='SCENE {scene_num} - AI GENERATED':fontsize=56:x=(w-text_w)/2:y=(h-text_h)/2-30:fontcolor=white:shadowcolor=black@0.8:shadowx=3:shadowy=3,"
        f"drawtext=text='DURATION {duration}s - PTS 0.0s':fontsize=28:x=(w-text_w)/2:y=(h-text_h)/2+40:fontcolor=yellow:shadowcolor=black@0.8:shadowx=2:shadowy=2"
    )

    cmd = [
        FFMPEG_EXE,
        "-y",
        "-loglevel", "error",
        "-f", "lavfi", "-i", filter_graph,
        "-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate=48000",
        "-map", "0:v:0",
        "-map", "1:a:0",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-pix_fmt", "yuv420p",
        "-g", "48",  # Keyframe every 2 seconds at 24fps
        "-keyint_min", "48",
        "-sc_threshold", "0",
        "-c:a", "aac",
        "-b:a", "128k",
        "-ar", "48000",
        "-ac", "2",
        "-t", str(duration),
        str(output_path),
    ]

    subprocess.run(cmd, check=True)
    return output_path
