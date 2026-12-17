import os
import re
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

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

BANNED_TERMS = {
    "weapon", "gun", "blood", "war", "cartoon", "anime",
    "illustration", "3d render", "cgi", "animation", "drawing",
    "vector", "kill", "death", "violence", "soldier", "army"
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

def clean_html(raw_html: str) -> str:
    return re.sub(r"<[^>]+>", "", raw_html or "").strip()

def pick_random_music(channel_id: str, fallback_file: Optional[str] = None) -> str:
    """Elige una pista .mp3 al azar de la carpeta /{channel_id}/ en la raiz del repositorio."""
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

def download_file(url: str, dest_path: str, headers: Optional[dict] = None) -> bool:
    try:
        req_headers = headers or {"User-Agent": "YouTubeShortsAutomation/1.0"}
        with requests.get(url, headers=req_headers, stream=True, timeout=25) as r:
            r.raise_for_status()
            with open(dest_path, "wb") as f:
                shutil.copyfileobj(r.raw, f)
        return os.path.exists(dest_path) and os.path.getsize(dest_path) > 50000
    except Exception:
        return False

def download_clips(query: str, pixabay_key: str, pexels_key: Optional[str], work_dir: str, needed: int = 4) -> List[dict]:
    """Busca y descarga hasta 4 clips reales distintos desde Pixabay, NASA y Wikimedia Commons."""
    downloaded = []
    used_urls = set()
    clean_query = query.strip()

    # 1. Pixabay Videos API (solo filmaciones reales)
    if pixabay_key and pixabay_key.strip():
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
                hits = r.json().get("hits", [])
                random.shuffle(hits)
                for hit in hits:
                    if len(downloaded) >= needed:
                        break
                    if not is_real_and_safe(hit.get("tags", "")):
                        continue
                    videos = hit.get("videos", {})
                    chosen = videos.get("medium") or videos.get("small")
                    if chosen and chosen.get("url") and chosen["url"] not in used_urls:
                        idx = len(downloaded)
                        out_path = os.path.join(work_dir, f"raw_{idx}.mp4")
                        if download_file(chosen["url"], out_path):
                            used_urls.add(chosen["url"])
                            downloaded.append({
                                "path": out_path,
                                "credit": f"Video por {hit.get('user', 'Autor')} en Pixabay (Licencia Pixabay)"
                            })
        except Exception:
            pass

    # 2. NASA Image and Video Library API (ideal para espacio_astronomia y ciencia)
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
                            idx = len(downloaded)
                            out_path = os.path.join(work_dir, f"raw_{idx}.mp4")
                            if download_file(mp4s[0], out_path):
                                used_urls.add(mp4s[0])
                                nasa_id = data.get("nasa_id", "NASA")
                                downloaded.append({
                                    "path": out_path,
                                    "credit": f"Cortesia de NASA ({nasa_id} - Dominio Publico)"
                                })
        except Exception:
            pass

    # 3. Wikimedia Commons API (con verificacion de licencia comercial y atribucion)
    if len(downloaded) < needed:
        try:
            r = requests.get(
                "https://wikimedia.org",
                headers={"User-Agent": "YouTubeShortsAutomation/1.0"},
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": f"filetype:video {clean_query}",
                    "gsrnamespace": 6,
                    "gsrlimit": 10,
                    "prop": "videoinfo",
                    "viprop": "url|extmetadata",
                    "format": "json"
                },
                timeout=12
            )
            if r.status_code == 200:
                pages = r.json().get("query", {}).get("pages", {}).values()
                for page in pages:
                    if len(downloaded) >= needed:
                        break
                    vinfo = page.get("videoinfo", [{}])[0]
                    video_url = vinfo.get("url", "")
                    if not video_url.lower().endswith((".mp4", ".webm", ".ogv")):
                        continue
                    extmeta = vinfo.get("extmetadata", {})
                    license_name = clean_html(extmeta.get("LicenseShortName", {}).get("value", ""))
                    # Solo aceptar licencias compatibles con uso comercial
                    if not any(ok in license_name.upper() for ok in ["CC0", "PUBLIC DOMAIN", "CC BY"]):
                        continue
                    if "NC" in license_name.upper():
                        continue
                    if not is_real_and_safe(page.get("title", "")):
                        continue
                    if video_url not in used_urls:
                        idx = len(downloaded)
                        out_path = os.path.join(work_dir, f"raw_{idx}.mp4")
                        if download_file(video_url, out_path):
                            used_urls.add(video_url)
                            artist = clean_html(extmeta.get("Artist", {}).get("value", "Wikimedia Commons"))
                            downloaded.append({
                                "path": out_path,
                                "credit": f"{artist} via Wikimedia Commons ({license_name})"
                            })
        except Exception:
            pass

    if not downloaded:
        raise HTTPException(status_code=404, detail=f"No se encontraron clips reales para: {clean_query}")

    return downloaded

async def generate_audio_and_subs(text: str, voice: str, audio_path: str, ass_path: str) -> float:
    """Genera voz con Edge-TTS y subtitulos .ass dinamicos palabra por palabra."""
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
