import os, uuid, subprocess, requests, edge_tts, re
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
    raw_audio = f"/tmp/raw_audio_{uid}.mp3"
    bgm_path = f"/tmp/bgm_{uid}.wav"
    final_audio = f"/tmp/final_audio_{uid}.mp3"
    ass_path = f"/tmp/subs_{uid}.ass"
    list_path = f"/tmp/list_{uid}.txt"
    out_path = f"/tmp/out_{uid}.mp4"
    clip_paths = []

    try:
        # 1. Voz limpia y natural sin cortes (rate +6%)
        communicate = edge_tts.Communicate(req.texto, req.voz, rate="+6%")
        sentence_chunks = []
        with open(raw_audio, "wb") as audio_file:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_file.write(chunk["data"])
                elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                    start_ms = chunk["offset"] / 10000
                    dur_ms = chunk["duration"] / 10000
                    sentence_chunks.append((start_ms, dur_ms, chunk["text"]))

        # 2. Subtitulos ASS modernos
        has_subs = False
        if sentence_chunks:
            has_subs = True
            ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Montserrat,36,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1.5,0,1,3.5,1,2,40,40,150,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass_header)
                for s_start, s_dur, s_text in sentence_chunks:
                    clauses = [c.strip() for c in re.split(r'[.,;:!?¿¡]+', s_text) if c.strip()]
                    if not clauses:
                        continue
                    total_chars = sum(len(c) + 3 for c in clauses)
                    curr = s_start
                    for clause in clauses:
                        c_dur = s_dur * ((len(clause) + 3) / total_chars)
                        words = clause.split()
                        groups = [words[i:i+3] for i in range(0, len(words), 3)]
                        g_chars = sum(sum(len(w) for w in g) + 1 for g in groups)
                        g_curr = curr
                        for g in groups:
                            g_dur = c_dur * ((sum(len(w) for w in g) + 1) / g_chars)
                            t_start = format_ass_time(g_curr)
                            t_end = format_ass_time(g_curr + g_dur)
                            text_chunk = " ".join(g).upper()
                            anim = r"{\fscx88\fscy88\t(0,75,\fscx100\fscy100)}" + text_chunk
                            f.write(f"Dialogue: 0,{t_start},{t_end},Default,,0,0,0,,{anim}\n")
                            g_curr += g_dur
                        curr += c_dur

        # 3. Pista de fondo ambiental mezclada por separado
        subprocess.run([
            "ffmpeg", "-y", "-f", "lavfi", "-t", "60",
            "-i", "sine=frequency=220:sample_rate=44100",
            "-af", "tremolo=f=0.6:d=0.7,lowpass=f=450,volume=0.12",
            bgm_path
        ], check=True)

        subprocess.run([
            "ffmpeg", "-y", "-i", raw_audio, "-i", bgm_path,
            "-filter_complex", "[0:a]volume=1.2[v];[1:a]volume=1.0[m];[v][m]amix=inputs=2:duration=first",
            "-c:a", "libmp3lame", "-b:a", "128k", final_audio
        ], check=True)

        # 4. Buscar clips HD en Pixabay con multiples respaldos
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {"User-Agent": "Mozilla/5.0"}
        hits = []
        last_status = 0
        last_text = ""

        for q_try in [query, query.split()[0] if query else "nature", "nature", "sky"]:
            if len(hits) >= 6:
                break
            r = requests.get(api_endpoint, params={"key": req.pixabay_key.strip(), "q": q_try, "per_page": 10}, headers=headers)
            last_status = r.status_code
            last_text = r.text[:150]
            if r.status_code == 200:
                new_hits = [h for h in r.json().get("hits", []) if "car" not in h.get("tags", "").lower() and "rally" not in h.get("tags", "").lower()]
                hits.extend(new_hits)

        if not hits:
            raise Exception(f"Pixabay devolvio 0 videos (Status {last_status}): {last_text}")

        for idx, hit in enumerate(hits[:8]):
            videos = hit["videos"]
            v_url = videos.get("small", {}).get("url") or videos.get("medium", {}).get("url") or videos.get("tiny", {}).get("url")
            if not v_url:
                continue
            raw_clip = f"/tmp/raw_{uid}_{idx}.mp4"
            norm_clip = f"/tmp/norm_{uid}_{idx}.mp4"
            r_vid = requests.get(v_url, headers=headers)
            if r_vid.status_code != 200 or len(r_vid.content) < 5000:
                continue
            with open(raw_clip, "wb") as f:
                f.write(r_vid.content)
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1", "-t", "3.5", "-i", raw_clip,
                "-vf", "scale=760:1352:force_original_aspect_ratio=increase,crop=720:1280:x='(iw-720)/2+sin(t)*10':y='(ih-1280)/2',fps=24",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", norm_clip
            ], check=True)
            os.remove(raw_clip)
            clip_paths.append(norm_clip)

        if not clip_paths:
            raise Exception("No se pudo descargar ningun clip valido de Pixabay")

        with open(list_path, "w") as f:
            for _ in range(3):
                for cp in clip_paths:
                    f.write(f"file '{cp}'\n")

        # 5. Ensamblar video final con subtítulos
        try:
            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio
            ]
            if has_subs:
                cmd.extend(["-vf", f"ass='{ass_path}'"])
            cmd.extend([
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", out_path
            ])
            subprocess.run(cmd, check=True)
        except Exception:
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio,
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", out_path
            ], check=True)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
