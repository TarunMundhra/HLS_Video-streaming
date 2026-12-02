"""Progressive HLS Assembler.

Slices generated scene MP4s into ~2-second .ts segments, manages presentation timestamp
discontinuities with #EXT-X-DISCONTINUITY, and dynamically maintains the #EXT-X-PLAYLIST-TYPE:EVENT
m3u8 playlist.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
from pathlib import Path
from typing import List, Optional

from pipeline.mock_gen import get_ffmpeg_binary


class HlsAssembler:
    """Manages progressive slicing of scene MP4s into an active HLS stream."""

    def __init__(
        self,
        job_dir: Path | str,
        target_segment_seconds: float = 2.0,
        ffmpeg_bin: Optional[str] = None,
    ) -> None:
        self.job_dir = Path(job_dir)
        self.seg_dir = self.job_dir / "seg"
        self.seg_dir.mkdir(parents=True, exist_ok=True)
        self.playlist_path = self.job_dir / "index.m3u8"
        self.target_segment_seconds = target_segment_seconds
        self.ffmpeg_bin = ffmpeg_bin or get_ffmpeg_binary()
        self.global_segment_index = 0
        self.scenes_appended = 0
        self._lock = threading.RLock()
        self.playlist_segments: List[dict] = []  # [{filename, duration, is_discontinuity}]
        self.is_finalized = False
        self._init_playlist()

    def _init_playlist(self) -> None:
        """Initializes an empty EVENT playlist header if not exists."""
        with self._lock:
            if not self.playlist_path.exists():
                self._write_playlist()

    def _write_playlist(self) -> None:
        """Atomically writes the index.m3u8 playlist."""
        lines = [
            "#EXTM3U",
            "#EXT-X-VERSION:3",
            f"#EXT-X-TARGETDURATION:{int(self.target_segment_seconds + 2)}",
            "#EXT-X-MEDIA-SEQUENCE:0",
            "#EXT-X-PLAYLIST-TYPE:EVENT",
        ]

        for item in self.playlist_segments:
            if item.get("discontinuity"):
                lines.append("#EXT-X-DISCONTINUITY")
            duration = item.get("duration", self.target_segment_seconds)
            lines.append(f"#EXTINF:{duration:.6f},")
            lines.append(f"seg/{item['filename']}")

        if self.is_finalized:
            lines.append("#EXT-X-ENDLIST")

        content = "\n".join(lines) + "\n"
        temp_file = self.job_dir / "index.m3u8.tmp"
        temp_file.write_text(content, encoding="utf-8")
        temp_file.replace(self.playlist_path)

    def append_scene(self, scene_mp4: Path | str, scene_num: int) -> List[str]:
        """Slices scene MP4 into ~2s .ts chunks and updates playlist.

        Args:
            scene_mp4: Path to the source MP4 for this scene.
            scene_num: The scene index (1-based).

        Returns:
            List of generated segment filenames.
        """
        scene_mp4 = Path(scene_mp4)
        if not scene_mp4.exists():
            raise FileNotFoundError(f"Scene video not found: {scene_mp4}")

        with self._lock:
            temp_seg_pattern = str(self.seg_dir / f"tmp_scene_{scene_num}_%03d.ts")

            # Slice the scene into ~2s MPEG-TS segments with matching GOP
            cmd = [
                self.ffmpeg_bin,
                "-y",
                "-loglevel", "error",
                "-i", str(scene_mp4),
                "-c", "copy",
                "-f", "segment",
                "-segment_time", str(self.target_segment_seconds),
                "-segment_list_type", "flat",
                temp_seg_pattern,
            ]
            subprocess.run(cmd, check=True)

            # Find all newly created temporary chunks
            temp_chunks = sorted(self.seg_dir.glob(f"tmp_scene_{scene_num}_*.ts"))
            if not temp_chunks:
                raise RuntimeError(f"No segments produced for scene {scene_num}")

            new_segment_names: List[str] = []
            for i, temp_chunk in enumerate(temp_chunks):
                final_name = f"seg_{self.global_segment_index:05d}.ts"
                final_path = self.seg_dir / final_name
                temp_chunk.replace(final_path)

                # Flag discontinuity for the first segment of each new scene (after the initial scene)
                is_discontinuity = (i == 0 and self.scenes_appended > 0)
                
                # Estimate or probe duration
                seg_duration = self.target_segment_seconds

                self.playlist_segments.append({
                    "filename": final_name,
                    "duration": seg_duration,
                    "discontinuity": is_discontinuity,
                    "scene_num": scene_num,
                })
                new_segment_names.append(final_name)
                self.global_segment_index += 1

            self.scenes_appended += 1
            self._write_playlist()
            return new_segment_names

    def finalize(self) -> None:
        """Marks playlist complete with #EXT-X-ENDLIST."""
        with self._lock:
            self.is_finalized = True
            self._write_playlist()

    def get_playlist_content(self) -> str:
        """Returns the latest playlist content."""
        with self._lock:
            if self.playlist_path.exists():
                return self.playlist_path.read_text(encoding="utf-8")
            return ""
