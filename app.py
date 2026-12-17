import os
import uuid
import random
import shutil
import subprocess
from typing import List, Optional
import requests
import edge_tts
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

# Busca las carpetas de cada canal directamente en la raiz del repositorio
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

BANNED_TERMS = {
    "weapon", "gun", "blood", "war", "cartoon", "anime",
    "illustration", "3d render", "cgi", "animation", "drawing", "vector", "kill", "death"
}

class CrearVideoRequest(BaseModel):
    texto: str
    keywords: str
    pixabay_key: str
    pexels_key: Optional[str] = None
    voz: str = "es-ES-AlvaroNeural"
    musica_file: Optional[str] = None
    channel_id: str = "historia_misterios"

def is_real_and_safe(text: str) -> bool:
    t = text.lower()
    return not any(bad in t for bad in BANNED_TERMS)

def pick_random_music(channel_id: str, fallback_file: Optional[str] = None) -> str:
    """Selecciona una pista .mp3 aleatoria dentro de /{channel_id}/ en la raiz."""
    clean_id = channel_id.strip()
    channel_folder = os.path.join(BASE_DIR, clean_id)
    if os.path.isdir(channel_folder):
        tracks = [f for f in os.listdir(channel_folder) if f.lower().endswith(".mp3")]
        if tracks:
            return os.path.join(channel_folder, random.choice(tracks))
    if fallback_file:
        fb_path = os.path.join(BASE_DIR, fallback_file.strip())
        if os.path.exists(fb_path):
            return fb_path
    return ""

def download_clips(query: str, pixabay_key: str, pexels_key: Optional[str], work_dir: str, needed: int = 4) -> List[dict]:
    """Descarga hasta 4 clips reales distintos (Pexels -> Pixabay -> NASA) ligeros para 512MB RAM."""
    downloaded = []
    used_urls = set()
    clean_query = query.strip()

    # 1. Pexels Videos API (si se envia pexels_key)
    if pexels_key and pexels_key.strip():
        try:
            r = requests.get(
                "https://pexels.com",
                headers={"Authorization": pexels_key.strip()},
                params={"query": clean_query, "orientation": "portrait", "per_page": 10},
                timeout=12
            )
            if r.status_code == 200:
                for vid in r.json().get("videos", []):
                    if len(downloaded) >= needed:
                        break
                    if not is_real_and_safe(vid.get("url", "")):
                        continue
                    files = [f for f in vid.get("video_files", []) if f.get("width", 0) >= 720 and f.get("file_type") == "video/mp4"]
                    if files:
                        best = sorted(files, key=lambda x: x["width"])[0]
                        if best["link"] not in used_urls:
                            used_urls.add(best["link"])
                            idx = len(downloaded)
                            out_path = os.path.join(work_dir, f"raw_{idx}.mp4")
                            with requests.get(best["link"], stream=True, timeout=20) as dl:
                                dl.raise_for_status()
                                with open(out_path, "wb") as f:
                                    shutil.copyfileobj(dl.raw, f)
                            downloaded.append({
                                "path": out_path,
                                "credit": f"Video por {vid['user']['name']} en Pexels"
                            })
        except Exception:
            pass

    # 2. Pixabay Videos API (solo filmaciones reales)
    if len(downloaded) < needed:
        try:
            r = requests.get(
                "https://pixabay.com",
                params={
                    "key": pixabay_key.strip(),
                    "q": clean_query,
                    "video_type": "film",
                    "safesearch": "true",
                    "per_page": 15
                },
                timeout=12
            )
            if r.status_code == 200:
                for hit in r.json().get("hits", []):
                    if len(downloaded) >= needed:
                        break
                    if not is_real_and_safe(hit.get("tags", "")):
                        continue
                    videos = hit.get("videos", {})
                    chosen = videos.get("medium") or videos.get("small")
                    if chosen and chosen.get("url") and chosen["url"] not in used_urls:
                        used_urls.add(chosen["url"])
                        idx = len(downloaded)
                        out_path = os.path.join(work_dir, f"raw_{idx}.mp4")
                        with requests.get(chosen["url"], stream=True, timeout=20) as dl:
                            dl.raise_for_status()
                            with open(out_path, "wb") as f:
                                shutil.copyfileobj(dl.raw, f)
                        downloaded.append({
                            "path": out_path,
                            "credit": f"Video por {hit.get('user', 'Autor')} en Pixabay"
                        })
        except Exception:
            pass

    # 3. Respaldo NASA Image and Video Library API
    if len(downloaded) < needed:
        try:
            r = requests.get(
                "https://nasa.gov",
                params={"q": clean_query, "media_type": "video"},
                timeout=12
            )
            if r.status_code == 200:
                items = r.json().get("collection", {}).get("items", [])
                for item in items[:10]:
                    if len(downloaded) >= needed:
                        break
                    data = item.get("data", [{}])[0]
                    meta_text = f"{data.get('title', '')} {data.get('description', '')}"
                    if not is_real_and_safe(meta_text):
                        continue
                    col_url = item.get("href")
                    if col_url:
                        assets = requests.get(col_url, timeout=10).json()
                        mp4s = [u for u in assets if u.endswith("~small.mp4") or u.endswith("~medium.mp4")]
                        if mp4s and mp4s[0] not in used_urls:
                            used_urls.add(mp4s[0])
                            idx = len(downloaded)
                            out_path = os.path.join(work_dir, f"raw_{idx}.mp4")
                            with requests.get(mp4s[0], stream=True, timeout=20) as dl:
                                dl.raise_for_status()
                                with open(out_path, "wb") as f:
                                    shutil.copyfileobj(dl.raw, f)
                            downloaded.append({
                                "path": out_path,
                                "credit": f"Cortesia de NASA ({data.get('nasa_id', '')})"
                            })
        except Exception:
            pass

    if not downloaded:
        raise HTTPException(status_code=404, detail=f"No se encontraron clips reales para: {clean_query}")

    return downloaded

async def generate_audio_and_subs(text: str, voice: str, audio_path: str, ass_path: str) -> float:
    """Genera locucion con Edge-TTS y subtitulos .ass dinamicos palabra por palabra."""
    communicate = edge_tts.Communicate(text.strip(), voice.strip())
    word_events = []

    with open(audio_path, "wb") as audio_file:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                audio_file.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                start_sec = chunk["offset"] / 10_000_000
                dur_sec = chunk["duration"] / 10_000_000
                word_events.append((start_sec, start_sec + dur_sec, chunk["text"]))

    def fmt_time(t: float) -> str:
        h = int(t // 3600)
        m = int((t % 3600) // 60)
        s = t % 60
        return f"{h}:{m:02d}:{s:05.2f}"

    ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,54,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,2,2,40,40,220,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [ass_header]
    for i in range(0, len(word_events), 3):
        group = word_events[i:i+3]
        for idx, (w_start, w_end, _) in enumerate(group):
            formatted_words = []
            for j, (_, _, w_text) in enumerate(group):
                clean_w = w_text.upper()
                if j == idx:
                    formatted_words.append(r"{\c&H00FFFF&}" + clean_w + r"{\c&HFFFFFF&}")
                else:
                    formatted_words.append(clean_w)
            lines.append(f"Dialogue: 0,{fmt_time(w_start)},{fmt_time(w_end)},Default,,0,0,0,,{' '.join(formatted_words)}\n")

    with open(ass_path, "w", encoding="utf-8") as f:
        f.writelines(lines)

    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", audio_path],
        capture_output=True, text=True, check=True
    )
    return float(probe.stdout.strip())

def normalize_clip(raw_path: str, out_path: str, duration: float):
    """Normaliza clip por clip a 720x1280 30fps para no desbordar 512MB de RAM."""
    subprocess.run([
        "ffmpeg", "-y", "-stream_loop", "-1", "-i", raw_path,
        "-t", f"{duration:.2f}",
        "-vf", "scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,fps=30,format=yuv420p",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-an",
        out_path
    ], check=True)

@app.post("/crear-video")
