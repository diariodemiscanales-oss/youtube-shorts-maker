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

def format_srt_time(ms):
    s, ms = divmod(max(0, int(ms)), 1000)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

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
        # 1. Voz + captura de tiempos compatible con WordBoundary y SentenceBoundary
        communicate = edge_tts.Communicate(req.texto, req.voz, rate="+14%")
        word_timings = []
        with open(audio_path, "wb") as audio_file:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_file.write(chunk["data"])
                elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                    start_ms = chunk["offset"] / 10000
                    dur_ms = chunk["duration"] / 10000
                    chunk_words = chunk["text"].split()
                    if chunk_words:
                        step = dur_ms / len(chunk_words)
                        for idx_w, w in enumerate(chunk_words):
                            word_timings.append((start_ms + idx_w * step, start_ms + (idx_w + 1) * step, w))

        # Agrupar en bloques de 3 palabras
        has_subs = False
        if word_timings:
            has_subs = True
            with open(srt_path, "w", encoding="utf-8") as srt_file:
                idx_sub = 1
                for i in range(0, len(word_timings), 3):
                    group = word_timings[i:i+3]
                    t_start = format_srt_time(group[0][0])
                    t_end = format_srt_time(group[-1][1] + 80)
                    text_chunk = " ".join(w[2] for w in group).upper()
                    srt_file.write(f"{idx_sub}\n{t_start} --> {t_end}\n{text_chunk}\n\n")
                    idx_sub += 1

        # 2. Buscar clips reales en Pixabay
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {"User-Agent": "Mozilla/5.0"}
        
        r = requests.get(api_endpoint, params={"key": req.pixabay_key, "q": query, "video_type": "film", "per_page": 12}, headers=headers)
        res = r.json() if r.status_code == 200 else {}
        hits = [h for h in res.get("hits", []) if "car" not in h.get("tags", "").lower() and "rally" not in h.get("tags", "").lower()]

        if len(hits) < 4:
            r_fb = requests.get(api_endpoint, params={"key": req.pixabay_key, "q": query.split()[0], "video_type": "film", "per_page": 10}, headers=headers)
            res_fb = r_fb.json() if r_fb.status_code == 200 else {}
            hits.extend(res_fb.get("hits", []))

        for idx, hit in enumerate(hits[:9]):
            videos = hit["videos"]
            v_url = videos.get("tiny", {}).get("url") or videos.get("small", {}).get("url")
            raw_clip = f"/tmp/raw_{uid}_{idx}.mp4"
            norm_clip = f"/tmp/norm_{uid}_{idx}.mp4"
            with open(raw_clip, "wb") as f:
                f.write(requests.get(v_url).content)
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1", "-t", "3.0", "-i", raw_clip,
                "-vf", "scale=540:960:force_original_aspect_ratio=increase,crop=540:960,fps=24",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27", norm_clip
            ], check=True)
            os.remove(raw_clip)
            clip_paths.append(norm_clip)

        with open(list_path, "w") as f:
            for _ in range(2):
                for cp in clip_paths:
                    f.write(f"file '{cp}'\n")

        # 3. Subtitulos blancos abajo en bloques de 3 palabras
        cmd = [
            "ffmpeg", "-y", "-threads", "1",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-i", audio_path
        ]
        if has_subs:
            vf_subs = f"subtitles={srt_path}:force_style='Alignment=2,MarginV=65,Fontsize=17,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BorderStyle=1,Outline=2,Bold=1'"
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
