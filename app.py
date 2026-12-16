import os
import re
import gc
import uuid
import random
import subprocess
import requests
import edge_tts
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

BANNED_TAGS = {
    "car", "cars", "rally", "man", "men", "woman", "women",
    "person", "people", "face", "portrait", "selfie", "girl", "boy", "crowd", "human"
}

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

def limpiar_archivos(rutas):
    for ruta in rutas:
        try:
            if ruta and os.path.exists(ruta):
                os.remove(ruta)
        except Exception:
            pass
    gc.collect()

@app.get("/")
def home():
    return {"status": "Servidor Render listo para Make (512MB Safe v2)"}

@app.post("/crear-video")
async def crear_video(req: VideoRequest, background_tasks: BackgroundTasks):
    uid = str(uuid.uuid4())[:8]
    raw_audio = f"/tmp/raw_audio_{uid}.mp3"
    final_audio = f"/tmp/final_audio_{uid}.m4a"
    ass_path = f"/tmp/subs_{uid}.ass"
    list_path = f"/tmp/list_{uid}.txt"
    out_path = f"/tmp/out_{uid}.mp4"
    clip_paths = []
    archivos_temporales = [raw_audio, final_audio, ass_path, list_path, out_path]

    try:
        api_key = req.pixabay_key.strip()
        if not api_key or len(api_key) < 10:
            raise RuntimeError(f"pixabay_key inválida o vacía recibida desde Make: '{api_key}'")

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
        gc.collect()

        # 2. Subtítulos ASS sincronizados en Montserrat
        has_subs = False
        if sentence_chunks:
            has_subs = True
            ass_header = """[Script Info]
ScriptType: v4.00+
PlayResX: 540
PlayResY: 960

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Montserrat,32,&H00FFFFFF,&H0000FFFF,&H00000000,&H80000000,-1,0,0,0,100,100,1.2,0,1,3.0,1,2,30,30,125,1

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
                        c_dur = (s_dur * 0.94) * (len(clause) / max(1, total_chars))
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
        gc.collect()

        # 3. Acorde ambiental de 3 notas + voz
        filtro_audio = (
            "sine=frequency=261.63:sample_rate=44100:duration=60[s1];"
            "sine=frequency=329.63:sample_rate=44100:duration=60[s2];"
            "sine=frequency=392.00:sample_rate=44100:duration=60[s3];"
            "[s1][s2][s3]amix=inputs=3:duration=first,tremolo=f=1.8:d=0.75,lowpass=f=1100,volume=0.18[m];"
            "[0:a]volume=1.15[v];"
            "[v][m]amix=inputs=2:duration=first[out]"
        )
        subprocess.run([
            "ffmpeg", "-y", "-threads", "1",
            "-i", raw_audio,
            "-filter_complex", filtro_audio,
            "-map", "[out]",
            "-c:a", "aac", "-b:a", "128k",
            final_audio
        ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.remove(raw_audio)
        gc.collect()

        # 4. Buscar 6 clips coherentes en Pixabay
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json, video/mp4, */*",
            "Referer": "https://pixabay.com"
        }
        hits = []
        seen_ids = set()
        debug_info = []

        q_list = [query]
        if query and len(query.split()) > 1:
            q_list.append(query.split()[0])
            q_list.append(query.split()[-1])
        q_list.append("nature abstract")

        for q_try in q_list:
            if len(hits) >= 6:
                break
            r = requests.get(
                api_endpoint,
                params={"key": api_key, "q": q_try, "per_page": 15},
                headers=headers,
                timeout=15
            )
            debug_info.append(f"q='{q_try}'->status:{r.status_code}")
            if r.status_code == 200:
                data_json = r.json()
                raw_hits = data_json.get("hits", [])
                debug_info.append(f"hits:{len(raw_hits)}")
                for h in raw_hits:
                    tags_set = {t.strip().lower() for t in h.get("tags", "").split(",")}
                    if h["id"] not in seen_ids and not (tags_set & BANNED_TAGS):
                        seen_ids.add(h["id"])
                        hits.append(h)
            else:
                debug_info.append(f"body:{r.text[:100]}")

        for idx, hit in enumerate(hits[:6]):
            videos = hit.get("videos", {})
            v_url = videos.get("tiny", {}).get("url") or videos.get("small", {}).get("url")
            if not v_url:
                debug_info.append(f"clip{idx}:sin_url")
                continue

            raw_clip = f"/tmp/raw_{uid}_{idx}.mp4"
            norm_clip = f"/tmp/norm_{uid}_{idx}.mp4"

            with requests.get(v_url, headers=headers, stream=True, timeout=20) as r_vid:
                if r_vid.status_code != 200:
                    debug_info.append(f"dl{idx}:status_{r_vid.status_code}")
                    continue
                with open(raw_clip, "wb") as f:
                    for chunk in r_vid.iter_content(chunk_size=65536):
                        f.write(chunk)

            if not os.path.exists(raw_clip) or os.path.getsize(raw_clip) < 5000:
                debug_info.append(f"dl{idx}:archivo_pequeno")
                if os.path.exists(raw_clip):
                    os.remove(raw_clip)
                continue

            subprocess.run([
                "ffmpeg", "-y", "-threads", "1", "-t", "2.8", "-i", raw_clip,
                "-vf", "scale=540:960:force_original_aspect_ratio=increase,crop=540:960,fps=24,format=yuv420p",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26", norm_clip
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            os.remove(raw_clip)
            clip_paths.append(norm_clip)
            archivos_temporales.append(norm_clip)
            gc.collect()

        if not clip_paths:
            raise RuntimeError(f"Sin clips válidos. Debug: {' | '.join(debug_info)}")

        # Mezclar orden en las siguientes vueltas
        with open(list_path, "w", encoding="utf-8") as f:
            for vuelta in range(4):
                lote = list(clip_paths)
                if vuelta > 0:
                    random.shuffle(lote)
                for cp in lote:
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
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-c:a", "copy",
                "-shortest", "-movflags", "+faststart", out_path
            ])
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio,
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-c:a", "copy",
                "-shortest", "-movflags", "+faststart", out_path
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        gc.collect()
        background_tasks.add_task(limpiar_archivos, archivos_temporales)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        limpiar_archivos(archivos_temporales)
        raise HTTPException(status_code=500, detail=str(e))
