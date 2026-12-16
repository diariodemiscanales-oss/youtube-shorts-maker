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

STOPWORDS_ES = {
    "EL", "LA", "LOS", "LAS", "UN", "UNA", "UNOS", "UNAS", "DE", "DEL",
    "AL", "A", "EN", "CON", "POR", "PARA", "SIN", "SOBRE", "ENTRE", "QUE",
    "COMO", "CUANDO", "DONDE", "QUIEN", "CUAL", "SU", "SUS", "TU", "TUS",
    "MI", "MIS", "SE", "LE", "LES", "LO", "NOS", "ES", "SON", "ERA", "FUE",
    "ESTA", "ESTÁ", "ESTAN", "ESTÁN", "TIENE", "TIENEN", "PUEDE", "PUEDEN",
    "HACE", "HACEN", "MAS", "MÁS", "PERO", "AUNQUE", "PORQUE", "ASI", "ASÍ",
    "ADEMAS", "ADEMÁS", "SOLO", "SÓLO", "MUY", "TAN", "SI", "SÍ", "NO", "NI", "O", "Y", "E", "U"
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
    candidatas = []
    for i, w in enumerate(mayus):
        limpia = re.sub(r'\W+', '', w)
        if len(limpia) >= 5 and limpia not in STOPWORDS_ES:
            candidatas.append((len(limpia), i))

    if not candidatas:
        return " ".join(mayus)

    # Resaltar únicamente 1 palabra clave importante en el bloque
    _, idx_clave = max(candidatas, key=lambda x: x[0])
    resultado = []
    for i, w in enumerate(mayus):
        if i == idx_clave:
            resultado.append(r"{\c&H0000E5FF&}" + w + r"{\c&H00FFFFFF&}")
        else:
            resultado.append(w)
    return " ".join(resultado)

@app.get("/")
def home():
    return {"status": "Servidor Render listo (Sin Subrayado + Filtro Estricto Tags)"}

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

        # Subtítulos ASS sin subrayado (Underline=0) y solo palabras importantes en amarillo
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

        # Música con pulso rápido a 120 BPM (tremolo 4.0Hz) + bajo rítmico
        filtro_audio = (
            "sine=frequency=130.81:sample_rate=44100:duration=60[b1];"
            "sine=frequency=329.63:sample_rate=44100:duration=60[s1];"
            "sine=frequency=523.25:sample_rate=44100:duration=60[s2];"
            "[b1][s1][s2]amix=inputs=3:duration=first,tremolo=f=4.0:d=0.80,lowpass=f=2800,volume=0.28[m];"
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

        # Búsqueda estricta: exigir que la palabra clave principal esté en los tags del video
        query = req.keywords.strip().lower()
        sujeto_principal = query.split()[0] if query else ""
        api_endpoint = "https://pixabay.com" + "/api/videos/"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            "Accept": "application/json"
        }
        hits_estrictos = []
        hits_respaldo = []
        seen_ids = set()

        q_list = [query]
        if sujeto_principal and sujeto_principal != query:
            q_list.append(sujeto_principal)

        for q_try in q_list:
            if len(hits_estrictos) >= 8:
                break
            r = requests.get(
                api_endpoint,
                params={"key": api_key, "q": q_try, "per_page": 30, "order": "popular"},
                headers=headers,
                timeout=15
            )
            if r.status_code == 200:
                for h in r.json().get("hits", []):
                    if h["id"] in seen_ids:
                        continue
                    tags_raw = h.get("tags", "").lower()
                    tags_set = {t.strip() for t in tags_raw.split(",")}
                    if tags_set & BANNED_TAGS:
                        continue
                    seen_ids.add(h["id"])
                    # Comprobar si el sujeto exacto aparece en las etiquetas
                    if sujeto_principal and sujeto_principal in tags_raw:
                        hits_estrictos.append(h)
                    else:
                        hits_respaldo.append(h)

        # Usar SOLO los videos que contienen el sujeto exacto; solo si hay 0, usar respaldo
        hits_finales = hits_estrictos if hits_estrictos else hits_respaldo[:6]

        for idx, hit in enumerate(hits_finales[:8]):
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

            # Si hay pocos videos reales del sujeto (ej. 2 de ornitorrinco), sacar hasta 4 tomas distintas (0s, 2.5s, 5s, 7.5s)
            if len(hits_finales) <= 3:
                offsets = ["0", "2.5", "5.0", "7.5"]
            elif len(hits_finales) <= 5:
                offsets = ["0", "3.0"]
            else:
                offsets = ["0"]

            for sub_idx, ss in enumerate(offsets):
                norm_clip = f"/tmp/norm_{uid}_{idx}_{sub_idx}.mp4"
                # Alternar ligero zoom en tomas secundarias para que parezcan planos distintos
                vf_filter = (
                    "scale=540:960:force_original_aspect_ratio=increase,crop=540:960,fps=24,format=yuv420p"
                    if sub_idx % 2 == 0 else
                    "scale=600:1066:force_original_aspect_ratio=increase,crop=540:960,fps=24,format=yuv420p"
                )
                res = subprocess.run([
                    "ffmpeg", "-y", "-threads", "1", "-ss", ss, "-t", "1.8", "-i", raw_clip,
                    "-vf", vf_filter,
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
