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

def format_ass_time(ms):
    cs = max(0, int(ms / 10))
    s, cs = divmod(cs, 100)
    m, s = divmod(s, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"

@app.get("/")
def home():
    return {"status": "Servidor Render listo para Make"}

@app.post("/crear-video")
async def crear_video(req: VideoRequest):
    uid = str(uuid.uuid4())[:8]
    audio_path = f"/tmp/audio_{uid}.mp3"
    ass_path = f"/tmp/subs_{uid}.ass"
    bgm_path = f"/tmp/bgm_{uid}.mp3"
    list_path = f"/tmp/list_{uid}.txt"
    out_path = f"/tmp/out_{uid}.mp4"
    clip_paths = []

    try:
        # 1. Voz expresiva + tiempos ponderados por longitud de palabra
        communicate = edge_tts.Communicate(req.texto, req.voz, rate="+15%")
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
                        total_chars = sum(len(w) + 2 for w in chunk_words)
                        curr = start_ms
                        for w in chunk_words:
                            w_dur = dur_ms * ((len(w) + 2) / total_chars)
                            word_timings.append((curr, curr + w_dur, w))
                            curr += w_dur

        # 2. Subtitulos ASS dinamicos (pequenos, abajo, 2-3 palabras con animacion pop)
        has_subs = False
        if word_timings:
            has_subs = True
            ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 540
PlayResY: 960

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,28,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,2.5,1,2,30,30,110,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass_header)
                for i in range(0, len(word_timings), 3):
                    group = word_timings[i:i+3]
                    t_start = format_ass_time(group[0][0])
                    t_end = format_ass_time(group[-1][1])
                    text_chunk = " ".join(w[2] for w in group).upper()
                    anim = r"{\fscx85\fscy85\t(0,80,\fscx100\fscy100)}" + text_chunk
                    f.write(f"Dialogue: 0,{t_start},{t_end},Default,,0,0,0,,{anim}\n")

        # 3. Musica ambiental suave libre de derechos
        has_bgm = False
        try:
            bgm_url = "https://wikimedia.org"
            r_bgm = requests.get(bgm_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            if r_bgm.status_code == 200 and len(r_bgm.content) > 10000:
                with open(bgm_path, "wb") as f:
                    f.write(r_bgm.content)
                has_bgm = True
        except Exception:
            has_bgm = False

        # 4. Buscar hasta 9 clips reales en Pixabay con micro-movimiento continuo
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
                "-vf", "scale=580:1032:force_original_aspect_ratio=increase,crop=540:960:x='(iw-540)/2+sin(t)*8':y='(ih-960)/2',fps=24",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27", norm_clip
            ], check=True)
            os.remove(raw_clip)
            clip_paths.append(norm_clip)

        with open(list_path, "w") as f:
            for _ in range(2):
                for cp in clip_paths:
                    f.write(f"file '{cp}'\n")

        # 5. Ensamblar video + voz + musica bajita + subtitulos animados
        cmd = [
            "ffmpeg", "-y", "-threads", "1",
            "-f", "concat", "-safe", "0", "-i", list_path,
            "-i", audio_path
        ]
        if has_bgm:
            cmd.extend(["-stream_loop", "-1", "-i", bgm_path])
            filter_complex = "[1:a]volume=1.0[voice];[2:a]volume=0.10[music];[voice][music]amix=inputs=2:duration=first[aout]"
            if has_subs:
                filter_complex += f";[0:v]ass={ass_path}[vout]"
                cmd.extend(["-filter_complex", filter_complex, "-map", "[vout]", "-map", "[aout]"])
            else:
                cmd.extend(["-filter_complex", filter_complex, "-map", "0:v", "-map", "[aout]"])
        else:
            if has_subs:
                cmd.extend(["-vf", f"ass={ass_path}"])

        cmd.extend([
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "27",
            "-c:a", "aac", "-b:a", "128k",
            "-shortest", out_path
        ])
        subprocess.run(cmd, check=True)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
