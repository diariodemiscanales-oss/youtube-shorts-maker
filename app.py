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
        # 1. Voz fluida y natural (rate +8%)
        communicate = edge_tts.Communicate(req.texto, req.voz, rate="+8%")
        sentence_chunks = []
        with open(raw_audio, "wb") as audio_file:
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio_file.write(chunk["data"])
                elif chunk["type"] in ("WordBoundary", "SentenceBoundary"):
                    start_ms = chunk["offset"] / 10000
                    dur_ms = chunk["duration"] / 10000
                    sentence_chunks.append((start_ms, dur_ms, chunk["text"]))

        # 2. Subtitulos ASS sincronizados sin retraso y tamaño 36
        has_subs = False
        if sentence_chunks:
            has_subs = True
            ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 576
PlayResY: 1024

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Montserrat,36,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1.2,0,1,3.2,1,2,30,30,130,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
            with open(ass_path, "w", encoding="utf-8") as f:
                f.write(ass_header)
                for s_start, s_dur, s_text in sentence_chunks:
                    clauses = [c.strip() for c in re.split(r'[.,;:!?¿¡]+', s_text) if c.strip()]
                    if not clauses:
                        continue
                    total_chars = sum(len(c) for c in clauses)
                    curr = s_start
                    for clause in clauses:
                        c_dur = (s_dur * 0.94) * (len(clause) / total_chars)
                        words = clause.split()
                        groups = [words[i:i+3] for i in range(0, len(words), 3)]
                        g_chars = sum(sum(len(w) for w in g) for g in groups)
                        g_curr = curr
                        for g in groups:
                            g_dur = c_dur * (sum(len(w) for w in g) / max(1, g_chars))
                            t_start = format_ass_time(g_curr)
                            t_end = format_ass_time(g_curr + g_dur)
                            text_chunk = " ".join(g).upper()
                            anim = r"{\fscx88\fscy88\t(0,65,\fscx100\fscy100)}" + text_chunk
                            f.write(f"Dialogue: 0,{t_start},{t_end},Default,,0,0,0,,{anim}\n")
                            g_curr += g_dur
                        curr += c_dur

        # 3. Fondo musical ambiental audible (acorde calido con pulso suave)
        subprocess.run([
            "ffmpeg", "-y", "-threads", "1", "-f", "lavfi", "-t", "55",
            "-i", "sine=frequency=329.63:sample_rate=44100",
            "-af", "tremolo=f=1.5:d=0.65,lowpass=f=1000,volume=0.14",
            bgm_path
        ], check=True)

        subprocess.run([
            "ffmpeg", "-y", "-threads", "1", "-i", raw_audio, "-i", bgm_path,
            "-filter_complex", "[0:a]volume=1.15[v];[1:a]volume=1.0[m];[v][m]amix=inputs=2:duration=first",
            "-c:a", "libmp3lame", "-b:a", "128k", final_audio
        ], check=True)
        os.remove(bgm_path)

        # 4. Buscar 7 clips coherentes sin mezclar paisajes aleatorios
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {"User-Agent": "Mozilla/5.0"}
        hits = []
        seen_ids = set()

        q_list = [query]
        if query and len(query.split()) > 1:
            q_list.append(query.split()[-1])
            q_list.append(query.split()[0])
        q_list.append("macro wildlife")

        for q_try in q_list:
            if len(hits) >= 7:
                break
            r = requests.get(api_endpoint, params={"key": req.pixabay_key.strip(), "q": q_try, "per_page": 10}, headers=headers)
            if r.status_code == 200:
                for h in r.json().get("hits", []):
                    if h["id"] not in seen_ids and "car" not in h.get("tags", "").lower():
                        seen_ids.add(h["id"])
                        hits.append(h)

        for idx, hit in enumerate(hits[:7]):
            videos = hit["videos"]
            v_url = videos.get("small", {}).get("url") or videos.get("tiny", {}).get("url")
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
                "-vf", "scale=576:1024:force_original_aspect_ratio=increase,crop=576:1024,fps=24",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25", norm_clip
            ], check=True)
            os.remove(raw_clip)
            clip_paths.append(norm_clip)

        with open(list_path, "w") as f:
            for _ in range(2):
                for cp in clip_paths:
                    f.write(f"file '{cp}'\n")

        # 5. Ensamblar video final
        try:
            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio
            ]
            if has_subs:
                cmd.extend(["-vf", f"ass='{ass_path}'"])
            cmd.extend([
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", out_path
            ])
            subprocess.run(cmd, check=True)
        except Exception:
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio,
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", out_path
            ], check=True)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
