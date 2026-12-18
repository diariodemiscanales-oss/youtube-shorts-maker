import os
import uuid
import glob
import random
import shutil
import base64
import requests
import edge_tts
import PIL.Image

if not hasattr(PIL.Image, "ANTIALIAS"):
    PIL.Image.ANTIALIAS = PIL.Image.Resampling.LANCZOS

from typing import List, Optional
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from moviepy.editor import (
    VideoFileClip,
    AudioFileClip,
    CompositeAudioClip,
    concatenate_videoclips,
)
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

app = FastAPI()

def log(msg: str):
    print(msg, flush=True)

CANALES_CONFIG = {
    "historia_misterios": {"voz": "es-ES-AlvaroNeural", "carpeta_musica": "historia_misterios"},
    "supervivencia_prep": {"voz": "es-MX-JorgeNeural", "carpeta_musica": "supervivencia_prep"},
    "espacio_astronomia": {"voz": "es-AR-TomasNeural", "carpeta_musica": "espacio_astronomia"},
    "ciencia_cuerpo_mente": {"voz": "es-MX-DaliaNeural", "carpeta_musica": "ciencia_cuerpo_mente"},
    "ia_negocios": {"voz": "es-CO-GonzaloNeural", "carpeta_musica": "ia_negocios"},
}

TOKEN_URI = base64.b64decode("aHR0cHM6Ly9vYXV0aDIuZ29vZ2xlYXBpcy5jb20vdG9rZW4=").decode()
YT_SCOPE = base64.b64decode("aHR0cHM6Ly93d3cuZ29vZ2xlYXBpcy5jb20vYXV0aC95b3V0dWJlLnVwbG9hZA==").decode()
PIXABAY_VIDEOS_URL = "https://pixabay.com" + "/api/videos/"

class Escena(BaseModel):
    texto: str
    busqueda_video: str

class VideoItem(BaseModel):
    canal: str
    titulo: str
    descripcion: str
    tags: Optional[List[str]] = []
    escenas: List[Escena]

class LoteRequest(BaseModel):
    pixabay_api_key: Optional[str] = None
    videos: List[VideoItem]

def obtener_cliente_youtube():
    client_id = os.environ.get("YT_CLIENT_ID")
    client_secret = os.environ.get("YT_CLIENT_SECRET")
    refresh_token = os.environ.get("YT_REFRESH_TOKEN")

    if not all([client_id, client_secret, refresh_token]):
        raise RuntimeError("Faltan variables de entorno de YouTube en Render.")

    creds = Credentials(
        token=None,
        refresh_token=refresh_token,
        token_uri=TOKEN_URI,
        client_id=client_id,
        client_secret=client_secret,
        scopes=[YT_SCOPE],
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds)

def descargar_clip_pixabay(query: str, api_key: str, destino: str) -> bool:
    params = {
        "key": api_key,
        "q": query,
        "orientation": "vertical",
        "per_page": 5,
    }
    res = requests.get(PIXABAY_VIDEOS_URL, params=params, timeout=20)
    if res.status_code != 200:
        return False

    hits = res.json().get("hits", [])
    if not hits:
        params.pop("orientation", None)
        res = requests.get(PIXABAY_VIDEOS_URL, params=params, timeout=20)
        hits = res.json().get("hits", []) if res.status_code == 200 else []

    if not hits:
        return False

    video_elegido = random.choice(hits[:3])
    videos_dict = video_elegido.get("videos", {})
    video_url = (
        videos_dict.get("small", {}).get("url")
        or videos_dict.get("tiny", {}).get("url")
        or videos_dict.get("medium", {}).get("url")
    )
    if not video_url:
        return False

    with requests.get(video_url, stream=True, timeout=30) as r:
        r.raise_for_status()
        with open(destino, "wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                f.write(chunk)
    return True

async def generar_voz(texto: str, voz: str, salida_mp3: str):
    communicate = edge_tts.Communicate(texto, voz)
    await communicate.save(salida_mp3)

def recortar_vertical(clip: VideoFileClip) -> VideoFileClip:
    w, h = clip.size
    target_ratio = 9 / 16
    current_ratio = w / h

    if current_ratio > target_ratio:
        nuevo_w = int(h * target_ratio)
        x1 = (w - nuevo_w) // 2
        clip = clip.crop(x1=x1, y1=0, x2=x1 + nuevo_w, y2=h)
    elif current_ratio < target_ratio:
        nuevo_h = int(w / target_ratio)
        y1 = (h - nuevo_h) // 2
        clip = clip.crop(x1=0, y1=y1, x2=w, y2=y1 + nuevo_h)

    return clip.resize((540, 960))

def subir_a_youtube(youtube, archivo_mp4: str, video: VideoItem):
    body = {
        "snippet": {
            "title": video.titulo[:100],
            "description": f"[{video.canal.upper()}]\n\n{video.descripcion}",
            "tags": video.tags or ["shorts"],
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(archivo_mp4, chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
    response = None
    while response is None:
        _, response = request.next_chunk()
    return response.get("id")

async def procesar_un_video(video: VideoItem, api_key: str, youtube, indice: int, total: int):
    job_dir = f"/tmp/job_{uuid.uuid4().hex[:8]}"
    os.makedirs(job_dir, exist_ok=True)
    clips_abiertos = []
    audios_abiertos = []

    try:
        log(f"[{indice}/{total}] Iniciando {video.canal}: {video.titulo}")
        config = CANALES_CONFIG.get(
            video.canal,
            {"voz": "es-ES-AlvaroNeural", "carpeta_musica": "historia_misterios"},
        )
        voz = config["voz"]
        clips_escenas = []

        for idx, escena in enumerate(video.escenas):
            mp3_path = os.path.join(job_dir, f"voz_{idx}.mp3")
            mp4_path = os.path.join(job_dir, f"clip_{idx}.mp4")

            await generar_voz(escena.texto, voz, mp3_path)
            audio_clip = AudioFileClip(mp3_path)
            audios_abiertos.append(audio_clip)
            duracion = audio_clip.duration + 0.15

            ok = descargar_clip_pixabay(escena.busqueda_video, api_key, mp4_path)
            if not ok:
                descargar_clip_pixabay("abstract background dark", api_key, mp4_path)

            vid_clip = VideoFileClip(mp4_path).without_audio()
            clips_abiertos.append(vid_clip)

            if vid_clip.duration < duracion:
                vid_clip = vid_clip.loop(duration=duracion)
            else:
                vid_clip = vid_clip.subclip(0, duracion)

            vid_clip = recortar_vertical(vid_clip).set_audio(audio_clip)
            clips_escenas.append(vid_clip)

        log(f"[{indice}/{total}] Concatenando escenas para {video.canal}...")
        video_final = concatenate_videoclips(clips_escenas, method="compose")
        clips_abiertos.append(video_final)

        carpeta_musica = os.path.join("musica", config["carpeta_musica"])
        pistas = glob.glob(os.path.join(carpeta_musica, "*.mp3"))
        if pistas:
            musica_path = random.choice(pistas)
            musica_clip = AudioFileClip(musica_path)
            audios_abiertos.append(musica_clip)
            if musica_clip.duration < video_final.duration:
                musica_clip = musica_clip.loop(duration=video_final.duration)
            else:
                musica_clip = musica_clip.subclip(0, video_final.duration)
            musica_clip = musica_clip.volumex(0.12)
            audio_mezclado = CompositeAudioClip([video_final.audio, musica_clip])
            video_final = video_final.set_audio(audio_mezclado)

        salida_final = os.path.join(job_dir, "short_final.mp4")
        log(f"[{indice}/{total}] Renderizando MP4 para {video.canal}...")
        video_final.write_videofile(
            salida_final,
            fps=24,
            codec="libx264",
            audio_codec="aac",
            preset="ultrafast",
            threads=1,
            logger=None,
        )

        log(f"[{indice}/{total}] Subiendo a YouTube {video.canal}...")
        video_id = subir_a_youtube(youtube, salida_final, video)
        url_yt = "https://youtu.be" + str(video_id)
        log(f"[OK] Subido {video.canal} -> {url_yt}")
        return {"canal": video.canal, "status": "ok", "url": url_yt}

    except Exception as e:
        log(f"[ERROR] Fallo procesando {video.canal}: {e}")
        return {"canal": video.canal, "status": "error", "detalle": str(e)}

    finally:
        for c in clips_abiertos:
            try:
                c.close()
            except Exception:
                pass
        for a in audios_abiertos:
            try:
                a.close()
            except Exception:
                pass
        shutil.rmtree(job_dir, ignore_errors=True)

@app.get("/")
def health_check():
    return {"status": "ok", "servicio": "youtube-shorts-maker"}

@app.post("/crear-lote")
async def crear_lote(lote: LoteRequest):
    if not lote.videos:
        raise HTTPException(status_code=400, detail="La lista de videos está vacía.")

    api_key = lote.pixabay_api_key or os.environ.get("PIXABAY_API_KEY")
    if not api_key:
        raise HTTPException(status_code=500, detail="Falta PIXABAY_API_KEY en Render.")

    try:
        log("Autenticando con YouTube API...")
        youtube = obtener_cliente_youtube()
    except Exception as e:
        log(f"[ERROR] Fallo OAuth YouTube: {e}")
        raise HTTPException(status_code=500, detail=f"Error OAuth YouTube: {e}")

    resultados = []
    total = len(lote.videos)
    for i, video in enumerate(lote.videos, start=1):
        res = await procesar_un_video(video, api_key, youtube, i, total)
        resultados.append(res)

    return {"status": "completed", "resultados": resultados}
