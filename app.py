import os
import uuid
import glob
import random
import shutil
import base64
import subprocess
import requests
import edge_tts
from typing import List, Optional
from fastapi import FastAPI, BackgroundTasks, HTTPException
from pydantic import BaseModel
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

def obtener_duracion_audio(archivo_mp3: str) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries",
        "format=duration", "-of", "default=noprint_wrappers=1:nokey=1",
        archivo_mp3
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())

def renderizar_escena_ffmpeg(clip_in: str, audio_in: str, duracion: float, salida_mp4: str):
    filtro_video = (
        "scale=540:960:force_original_aspect_ratio=increase,"
        "crop=540:960,setsar=1,fps=24"
    )
    cmd = [
        "ffmpeg", "-y",
        "-stream_loop", "-1", "-i", clip_in,
        "-i", audio_in,
        "-t", f"{duracion:.2f}",
        "-vf", filtro_video,
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "28",
        "-c:a", "aac", "-b:a", "128k", "-ar", "44100", "-ac", "2",
        "-threads", "1",
        salida_mp4
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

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

    try:
        log(f"[{indice}/{total}] Iniciando {video.canal}: {video.titulo}")
        config = CANALES_CONFIG.get(
            video.canal,
            {"voz": "es-ES-AlvaroNeural", "carpeta_musica": "historia_misterios"},
        )
        voz = config["voz"]
        lista_concat = os.path.join(job_dir, "concat.txt")
        segmentos = []

        for idx, escena in enumerate(video.escenas):
            mp3_path = os.path.join(job_dir, f"voz_{idx}.mp3")
            raw_mp4 = os.path.join(job_dir, f"raw_{idx}.mp4")
            seg_mp4 = os.path.join(job_dir, f"seg_{idx}.mp4")

            await generar_voz(escena.texto, voz, mp3_path)
            duracion = obtener_duracion_audio(mp3_path) + 0.15

            ok = descargar_clip_pixabay(escena.busqueda_video, api_key, raw_mp4)
            if not ok:
                descargar_clip_pixabay("abstract background dark", api_key, raw_mp4)

            renderizar_escena_ffmpeg(raw_mp4, mp3_path, duracion, seg_mp4)
            segmentos.append(seg_mp4)

            if os.path.exists(raw_mp4):
                os.remove(raw_mp4)

        with open(lista_concat, "w") as f:
            for seg in segmentos:
                f.write(f"file '{seg}'\n")

        unido_mp4 = os.path.join(job_dir, "unido.mp4")
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", lista_concat, "-c", "copy", unido_mp4],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

        salida_final = os.path.join(job_dir, "short_final.mp4")
        carpeta_musica = os.path.join("musica", config["carpeta_musica"])
        pistas = glob.glob(os.path.join(carpeta_musica, "*.mp3"))

        if pistas:
            musica_path = random.choice(pistas)
            cmd_mix = [
                "ffmpeg", "-y",
                "-i", unido_mp4,
                "-stream_loop", "-1", "-i", musica_path,
                "-filter_complex", "[1:a]volume=0.12[bg];[0:a][bg]amix=inputs=2:duration=first[aout]",
                "-map", "0:v:0", "-map", "[aout]",
                "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
                salida_final
            ]
            subprocess.run(cmd_mix, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            salida_final = unido_mp4

        log(f"[{indice}/{total}] Subiendo a YouTube {video.canal}...")
        video_id = subir_a_youtube(youtube, salida_final, video)
        url_yt = "https://youtu.be" + str(video_id)
        log(f"[OK] Subido {video.canal} -> {url_yt}")

    except Exception as e:
        log(f"[ERROR] Fallo procesando {video.canal}: {e}")

    finally:
        shutil.rmtree(job_dir, ignore_errors=True)

async def procesar_lote_bg(lote: LoteRequest):
    api_key = lote.pixabay_api_key or os.environ.get("PIXABAY_API_KEY")
    if not api_key:
        log("[ERROR] Falta PIXABAY_API_KEY en Render.")
        return

    try:
        log("Autenticando con YouTube API...")
        youtube = obtener_cliente_youtube()
    except Exception as e:
        log(f"[ERROR] Fallo OAuth YouTube: {e}")
        return

    total = len(lote.videos)
    for i, video in enumerate(lote.videos, start=1):
        await procesar_un_video(video, api_key, youtube, i, total)
    log("=== LOTE COMPLETADO AL 100% ===")

@app.get("/")
def health_check():
    return {"status": "ok", "servicio": "youtube-shorts-maker"}

@app.post("/crear-lote", status_code=202)
async def crear_lote(lote: LoteRequest, background_tasks: BackgroundTasks):
    if not lote.videos:
        raise HTTPException(status_code=400, detail="La lista de videos está vacía.")

    background_tasks.add_task(procesar_lote_bg, lote)
    return {
        "status": "accepted",
        "mensaje": f"Procesando {len(lote.videos)} videos secuencialmente con FFmpeg en segundo plano.",
    }
