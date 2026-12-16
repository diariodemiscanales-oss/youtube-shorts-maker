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
    "person", "people", "face", "portrait", "selfie", "girl", "boy",
    "crowd", "human", "pool", "swimmer", "swimming pool", "athlete"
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

def formatear_dos_colores(palabras):
    mayus = [w.upper() for w in palabras]
    if len(mayus) == 1:
        return r"{\c&H0000E5FF&}" + mayus[0]
    # Resaltar en amarillo vibrante la palabra más larga (clave visual)
    idx_clave = max(range(len(mayus)), key=lambda i: len(re.sub(r'\W+', '', mayus[i])))
    resultado = []
    for i, w in enumerate(mayus):
        if i == idx_clave:
            resultado.append(r"{\c&H0000E5FF&}" + w + r"{\c&H00FFFFFF&}")
        else:
            resultado.append(w)
    return " ".join(resultado)

@app.get("/")
def home():
    return {"status": "Servidor Render listo (2 Colores + Cero Clips Intrusos)"}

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
            raise RuntimeError("pixabay_key invalida o vacia")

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

        # Subtítulos ASS a 2 colores (blanco + amarillo en palabra clave)
        has_subs = False
        if sentence_chunks:
            has_subs = True
            ass_header = (
                "[Script Info]\n"
                "ScriptType: v4.00+\n"
                "PlayResX: 540\n"
                "PlayResY: 960\n\n"
                "[V4+ Styles]\n"
                "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
                "Style: Default,Montserrat,38,&H00FFFFFF,&H0000E5FF,&H00000000,&H90000000,-1,0,0,0,100,100,1.2,0,1,3.5,1,2,30,30,210,1\n\n"
                "[Events]\n"
                "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
            )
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
                            text_chunk = formatear_dos_colores(g)
                            anim = r"{\fscx88\fscy88\t(0,65,\fscx100\fscy100)}" + text_chunk
                            f.write(f"Dialogue: 0,{t_start},{t_end},Default,,0,0,0,,{anim}\n")
                            g_curr += g_dur
                        curr += c_dur
        gc.collect()

        # Música con pulso más dinámico y rápido (tremolo 3.4Hz)
        filtro_audio = (
            "sine=frequency=329.63:sample_rate=44100:duration=60[s1];"
            "sine=frequency=440.00:sample_rate=44100:duration=60[s2];"
            "sine=frequency=523.25:sample_rate=44100:duration=60[s3];"
            "[s1][s2][s3]amix=inputs=3:duration=first,tremolo=f=3.4:d=0.70,lowpass=f=2600,volume=0.28[m];"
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

        # Buscar SOLO por la frase completa o el sujeto principal (primera palabra), NUNCA verbos sueltos como 'swimming'
        query = req.keywords.strip()
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json"
        }
        hits = []
        seen_ids = set()

        q_list = [query]
        if query and len(query.split()) > 1:
            q_list.append(query.split()[0])

        for q_try in q_list:
            if len(hits) >= 10:
                break
            r = requests.get(
                api_endpoint,
                params={"key": api_key, "q": q_try, "per_page": 25, "order": "popular"},
                headers=headers,
                timeout=15
            )
            if r.status_code == 200:
                for h in r.json().get("hits", []):
                    tags_set = {t.strip().lower() for t in h.get("tags", "").split(",")}
                    if h["id"] not in seen_ids and not (tags_set & BANNED_TAGS):
                        seen_ids.add(h["id"])
                        hits.append(h)

        # Extraer múltiples fragmentos de 1.8s si hay pocos videos exactos del animal/objeto
        for idx, hit in enumerate(hits[:8]):
            videos = hit.get("videos", {})
            v_url = videos.get("small", {}).get("url") or videos.get("medium", {}).get("url")
            if not v_url:
                continue

            raw_clip = f"/tmp/raw_{uid}_{idx}.mp4"
            with requests.get(v_url, headers=headers, stream=True, timeout=20) as r_vid:
                if r_vid.status_code != 200:
                    continue
                with open(raw_clip, "wb") as f:
                    for chunk in r_vid.iter_content(chunk_size=65536):
                        f.write(chunk)

            if not os.path.exists(raw_clip) or os.path.getsize(raw_clip) < 15000:
                if os.path.exists(raw_clip):
                    os.remove(raw_clip)
                continue

            # Si hay pocos videos exactos (ej. ornitorrinco), sacar 2 tomas distintas (0s y 3s) del mismo video HD
            offsets = ["0", "3.0"] if len(hits) <= 4 else ["0"]
            for sub_idx, ss in enumerate(offsets):
                norm_clip = f"/tmp/norm_{uid}_{idx}_{sub_idx}.mp4"
                res = subprocess.run([
                    "ffmpeg", "-y", "-threads", "1", "-ss", ss, "-t", "1.8", "-i", raw_clip,
                    "-vf", "scale=540:960:force_original_aspect_ratio=increase,crop=540:960,fps=24,format=yuv420p",
                    "-an", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", norm_clip
                ], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                if res.returncode == 0 and os.path.exists(norm_clip) and os.path.getsize(norm_clip) > 5000:
                    clip_paths.append(norm_clip)
                    archivos_temporales.append(norm_clip)

            os.remove(raw_clip)
            gc.collect()

        if not clip_paths:
            raise RuntimeError("No se encontraron clips en calidad HD en Pixabay para ese sujeto.")

        with open(list_path, "w", encoding="utf-8") as f:
            for vuelta in range(4):
                lote = list(clip_paths)
                if vuelta > 0:
                    random.shuffle(lote)
                for cp in lote:
                    f.write(f"file '{cp}'\n")

        try:
            cmd = [
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio
            ]
            if has_subs:
                cmd.extend(["-vf", f"ass='{ass_path}'"])
            cmd.extend([
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                "-c:a", "copy",
                "-shortest", "-movflags", "+faststart", out_path
            ])
            subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            subprocess.run([
                "ffmpeg", "-y", "-threads", "1",
                "-f", "concat", "-safe", "0", "-i", list_path,
                "-i", final_audio,
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23",
                "-c:a", "copy",
                "-shortest", "-movflags", "+faststart", out_path
            ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        gc.collect()
        background_tasks.add_task(limpiar_archivos, archivos_temporales)

        return FileResponse(out_path, media_type="video/mp4", filename=f"short_{uid}.mp4")

    except Exception as e:
        limpiar_archivos(archivos_temporales)
        raise HTTPException(status_code=500, detail=str(e))
