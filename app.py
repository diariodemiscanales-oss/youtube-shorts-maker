import os, uuid, subprocess, requests, edge_tts
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

class VideoRequest(BaseModel):
    texto: str
    keywords: str
    pixabay_key: str
    voz: str = "es-MX-JorgeNeural"

@app.get("/")
def home():
    return {"status": "Servidor Render listo para Make"}

@app.post("/crear-video")
async def crear_video(req: VideoRequest):
    uid = str(uuid.uuid4())[:8]
    audio_path = f"/tmp/audio_{uid}.mp3"
    srt_path = f"/tmp/subs_{uid}.srt"
    list_path = f"/tmp/list_{uid}.txt"
    out_path = f"/tmp/out_{uid}.mp4"
    clip_paths = []

    try:
        # 1. Voz mas natural + subtitulos sincronizados
        communicate = edge_tts.Communicate(req.texto, req.voz, rate="+12%")
        submaker = edge_tts.SubMaker()
        with open(audio_path, "wb") as audio_file:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_file.write(chunk["data"])
                elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                    submaker.feed(chunk)

        srt_content = submaker.get_srt() if hasattr(submaker, "get_srt") else str(submaker)
        has_subs = bool(srt_content and srt_content.strip())
        if has_subs:
            with open(srt_path, "w", encoding="utf-8") as srt_file:
                srt_file.write(srt_content)

        # 2. Buscar clips populares y coherentes en Pixabay
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {"User-Agent": "Mozilla/5.0"}
        
        r = requests.get(api_endpoint, params={"key": req.pixabay_key, "q": query, "order": "popular", "per_page": 4}, headers=headers)
        res = r.json() if r.status_code == 200 else {}
        hits = res.get("hits", [])

        if not hits:
            r_fb = requests.get(api_endpoint, params={"key": req.pixabay_key, "q": "nature earth", "order": "popular", "per_page": 4}, headers=headers)
            res_fb = r_fb.json() if r_fb.status_code == 200 else {}
            hits = res_fb.get("hits", [])

        for idx, hit in enumerate(hits[:4]):
            videos = hit["videos"]
            v_url = videos.get("tiny", {}).get("url") or videos.get("small", {}).get("url")
            raw_clip = f"/tmp/raw_{uid}_{idx}.mp4"
            norm_clip = f"/tmp/norm_{uid}_{idx}.mp4"
            with open(raw_clip, "wb") as f:
                f.write(requests.get(v_url).content)
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1", "-t", "4", "-i", raw_clip,
                "-vf", "scale=540:960:force_original_aspect_ratio=increase,crop=540:960,fps=24",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27", norm_clip
            ], check=True)
            os.remove(raw_clip)
            clip_paths.append(norm_clip)

        with open(list_path, "w") as f:
            for _ in range(4):
                for cp in clip_paths:
                    f.write(f"file '{cp}'\n")

        # 3. Subtitulos blancos abajo, limpios y legibles
        cmd = [
            "ffmpeg", "-y", "-threads", "1",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-i", audio_path
        ]
        if has_subs:
            vf_subs = f"subtitles={srt_path}:force_style='Alignment=2,MarginV=55,Fontsize=13,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,Bold=1'"
            cmd.extend(["-vf", vf_subs])
        
        cmd.extend([
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", out_path
        ])
        subprocess.run(cmd, check=True)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
