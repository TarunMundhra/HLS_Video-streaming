# Generative Video Streaming MVP: Technical Interview Defense Guide

This guide breaks down how to defend the **Progressive Generative Video Streaming** architecture in an engineering interview for **SDE-1 Systems, Backend, or AI Engineering** roles.

---

## 1. The Core Architecture & Data Flow

```
[ Browser / hls.js ]
        │
        ├── 1. POST /api/jobs ──────────────────────────┐
        ├── 2. GET /stream/{job_id}/index.m3u8 ───────┐ │
        ├── 3. GET /stream/{job_id}/seg/{filename} ─┐ │ │
        └── 4. GET /api/jobs/{job_id}/events (SSE) ─┼─┼─┼─┐
                                                    │ │ │ │
                                       ┌────────────▼─▼─▼─▼───────────┐
                                       │ FastAPI Application Server   │
                                       │ - Anti-404 Manifest Holding  │
                                       │ - EventSource Broadcaster    │
                                       │ - Segment Cache-Control      │
                                       └──────────────┬───────────────┘
                                                      │ (asyncio.to_thread)
                                       ┌──────────────▼───────────────┐
                                       │ Scene Generation Worker DAG  │
                                       │ (Synthetic / AI Diffusion)   │
                                       └──────────────┬───────────────┘
                                                      │ (raw_scene_X.mp4)
                                       ┌──────────────▼───────────────┐
                                       │ Progressive HLS Assembler    │
                                       │ - Slices ~2.0s .ts chunks    │
                                       │ - Injects #EXT-X-DISCONT.    │
                                       │ - Writes #EXT-X-PLAYLIST:    │
                                       │   EVENT + #EXT-X-ENDLIST     │
                                       └──────────────────────────────┘
```

---

## 2. Deep Dive: The 4 Core Interview Scenarios

### Question 1: *"Why doesn't the player freeze or crash across scene boundaries?"*
**Your Defense:**
> *"In generative video systems, each scene is rendered by a separate diffusion or rendering model as an independent MP4 container. Each container resets its Presentation Timestamps (PTS) back to `0.000000s`. If we concatenated these `.ts` segments without special handling, the browser's Media Source Extensions (MSE) decoder would see timestamps jump backward from e.g. `4.0s` back to `0.0s`, causing decoder pipeline stalls, frame freezes, or fatal decode errors.*
> 
> *To solve this, our Progressive HLS Assembler detects scene transitions and dynamically injects `#EXT-X-DISCONTINUITY` in the `index.m3u8` manifest before the first segment of the new scene. When `hls.js` reads this tag, it resets its internal timestamp offset parser and flushes decoder buffers cleanly without interrupting playback."*

---

### Question 2: *"How did you prevent race conditions between job creation and client playback startup?"*
**Your Defense:**
> *"When a client triggers `POST /api/jobs`, the web player attaches `hls.js` immediately to `GET /stream/{job_id}/index.m3u8`. If the server immediately returned a `404 Not Found` because the first segment is still rendering, `hls.js` would throw a fatal `manifestLoadError` and stop polling permanently.*
> 
> *Instead of polling from the frontend or returning an empty manifest (which causes `levelEmptyError`), we implemented an **anti-404 holding pattern** on the `/index.m3u8` endpoint. The FastAPI handler holds the HTTP connection open, asynchronously awaiting up to 6.0 seconds until the first scene slice is written to disk. As soon as the first segment appears, the server returns the playlist with `200 OK`, allowing immediate playback with minimum TTFF."*

---

### Question 3: *"Why did you choose HLS over WebSockets or WebRTC for AI video streaming?"*
**Your Defense:**
> *"We evaluated three streaming protocols against four architectural requirements:*
> 
> 1. **CDN Caching & Egress Costs**: Generative scenes produce immutable video chunks. With HLS, each `.ts` chunk is served with `Cache-Control: public, max-age=3600`, allowing standard CDNs (Cloudflare, Fastly) or edge caches to serve 1,000 viewers without multiplying GPU compute or server bandwidth. WebRTC and WebSockets require stateful 1:1 server memory and bandwidth per viewer.
> 2. **Range Requests & Scrubbing**: HLS `.ts` chunks natively support byte-range HTTP requests and player scrubbing.
> 3. **Connection Resilience**: WebSockets drop on temporary mobile packet loss; HLS automatically retries segment fetches over stateless HTTP.
> 4. **Bandwidth Adaptation (ABR)**: HLS allows introducing multiple bitrate tiers (1080p, 720p, 480p) via master manifests."*

---

### Question 4: *"How do you keep the server non-blocking during heavy FFmpeg transcoding and slicing?"*
**Your Defense:**
> *"Python's FastAPI runs on an asynchronous event loop (`asyncio`). FFmpeg execution is synchronous, CPU-intensive, and disk I/O bound. Calling `subprocess.run()` directly inside an async route would block the entire event loop, freezing all concurrent requests (such as chunk downloads, health checks, and SSE streams).*
> 
> *To prevent this, all FFmpeg invocations and disk slicing operations are offloaded using `asyncio.to_thread()`, delegating execution to Python's internal threadpool. This ensures the event loop remains 100% available to serve video range requests with sub-millisecond response times."*

---

## 3. Key Performance Metrics Explained

| Metric | Meaning | Production Benchmark |
| :--- | :--- | :--- |
| **TTFF (Time to First Frame)** | Duration from job submission until the browser decodes and paints the first video frame. | Under **3–5 seconds** (vs 30+ seconds for batch rendering). |
| **Segment Target Duration** | Duration of individual `.ts` chunks. | **2.0 seconds** (optimal tradeoff between manifest overhead and low TTFF). |
| **Live Sync Buffer** | Number of segments `hls.js` maintains in its playback buffer. | `liveSyncDurationCount: 1` (instant start). |
| **Discontinuity Count** | Count of `#EXT-X-DISCONTINUITY` transitions. | Exactly `Total Scenes - 1`. |

---

## 4. How to Run Locally

### Start the FastAPI Server
```powershell
O:\hls_env\Scripts\python.exe -m uvicorn server.app:app --host 127.0.0.1 --port 8000 --reload
```

### Open the Test Player
Open your browser to:
[http://127.0.0.1:8000](http://127.0.0.1:8000)

### Run Automated Tests
```powershell
O:\hls_env\Scripts\python.exe -m pytest tests/test_pipeline.py -v
```
