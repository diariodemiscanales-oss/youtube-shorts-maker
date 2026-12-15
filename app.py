import os, uuid, subprocess, requests, edge_tts
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

class VideoRequest(BaseModel):
    texto: str
    keywords: str
    pixabay_key: str
    voz: str = "es-ES-AlvaroNeural"

@app.get("/")
def home():
    return {"status": "Servidor Render listo para Make"}

@app.post("/crear-video")
async def crear_video(req: VideoRequest):
    uid = str(uuid.uuid4())[:8]
    audio_path = f"/tmp/audio_{uid}.mp3"
    list_path = f"/tmp/list_{uid}.txt"
    out_path = f"/tmp/out_{uid}.mp4"
    clip_paths = []

    try:
        # 1. Generar voz neuronal gratis con Edge-TTS
        communicate = edge_tts.Communicate(req.texto, req.voz, rate="+6%")
        await communicate.save(audio_path)

        # 2. Buscar hasta 4 videos distintos en Pixabay
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {"User-Agent": "Mozilla/5.0"}
        
        r = requests.get(api_endpoint, params={"key": req.pixabay_key, "q": query, "per_page": 4}, headers=headers)
        res = r.json() if r.status_code == 200 else {}
        hits = res.get("hits", [])

        if not hits:
            r_fb = requests.get(api_endpoint, params={"key": req.pixabay_key, "q": "abstract nature", "per_page": 4}, headers=headers)
            res_fb = r_fb.json() if r_fb.status_code == 200 else {}
            hits = res_fb.get("hits", [])

        if not hits:
            raise Exception(f"Pixabay no devolvio resultados (Status {r.status_code}): {r.text[:150]}")

        # Descargar y recortar cada clip a 7 segundos en vertical (9:16)
        for idx, hit in enumerate(hits[:4]):
            videos = hit["videos"]
            v_url = videos.get("medium", {}).get("url") or videos.get("small", {}).get("url")
            raw_clip = f"/tmp/raw_{uid}_{idx}.mp4"
            norm_clip = f"/tmp/norm_{uid}_{idx}.mp4"
            with open(raw_clip, "wb") as f:
                f.write(requests.get(v_url).content)
            subprocess.run([
                "ffmpeg", "-y", "-t", "7", "-i", raw_clip,
                "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,fps=30",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", norm_clip
            ], check=True)
            clip_paths.append(norm_clip)

        # Crear lista de concatenacion
        with open(list_path, "w") as f:
            for _ in range(3):
                for cp in clip_paths:
                    f.write(f"file '{cp}'\n")

        # 3. Unir todos los clips + el audio de Edge-TTS
        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-i", audio_path,
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k",
            "-shortest", out_path
        ]
        subprocess.run(cmd, check=True)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
