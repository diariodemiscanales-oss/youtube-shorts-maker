import os
import re
import gc
import math
import wave
import struct
import random
import shutil
import tempfile
import subprocess
import requests
import edge_tts
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

ENV_PIXABAY_KEY = os.getenv("PIXABAY_API_KEY", "").strip()
USER_AGENT = "YouTubeShortsBot/1.0 (contact@example.com)"

PIXABAY_ENDPOINT = "https://" + "pixabay.com" + "/api/videos/"
NASA_ENDPOINT = "https://" + "images-api." + "nasa.gov" + "/search"
WIKIMEDIA_ENDPOINT = "https://" + "commons." + "wikimedia.org" + "/w/api.php"

BANNED_TERMS = {
    "weapon", "weapons", "gun", "guns", "rifle", "pistol", "bullet", "shoot",
    "shooting", "war", "military", "army", "soldier", "blood", "gore", "kill",
    "killing", "murder", "dead", "death", "cartoon", "animation", "animated",
    "anime", "3d", "cgi", "render", "illustration", "vector", "drawing",
    "person", "people", "man", "men", "woman", "women", "girl", "boy",
    "child", "children", "kid", "kids", "human", "face", "portrait", "crowd",
    "selfie", "couple", "family", "baby", "hand", "hands", "finger", "body",
    "smoke", "abstract", "ink", "background", "bokeh", "particles", "swan",
    "duck", "diver", "scuba", "diving", "swimmer"
}

STOPWORDS_ES = {
    "el", "la", "los", "las", "un", "una", "unos", "unas", "de", "del", "al",
    "a", "ante", "bajo", "cabe", "con", "contra", "desde", "durante", "en",
    "entre", "hacia", "hasta", "mediante", "para", "por", "segun", "sin",
    "so", "sobre", "tras", "versus", "via", "y", "e", "ni", "o", "u", "pero",
    "mas", "sino", "que", "cual", "quien", "cuyo", "donde", "cuando", "como",
    "cuanto", "si", "no", "ya", "muy", "tan", "menos", "este", "esta",
    "estos", "estas", "ese", "esa", "esos", "esas", "aquel", "aquella", "su",
    "sus", "mi", "mis", "tu", "tus", "nuestro", "nuestra", "le", "les", "lo",
    "se", "me", "te", "nos", "es", "son", "fue", "era", "ser", "estar",
    "estan", "hay", "tiene", "tienen", "puede", "pueden", "hace", "hacen",
    "todo", "toda", "todos", "todas", "otro", "otra", "otros", "otras", "cada",
    "solo", "tambien", "asi", "aqui", "alli", "ahora", "antes", "despues",
    "sabias", "dato", "curioso", "increible", "realmente", "verdad", "sobreviviendo",
    "preferirias", "cotidiana", "elimine", "vivir", "siempre", "toda", "vida"
}


class VideoRequest(BaseModel):
    texto: str = ""
    guion: str = ""
    keywords: str = ""
    escena1: str = ""
    escena2: str = ""
    pixabay_key: str = ""
    voz: str = "es-MX-JorgeNeural"
    titulo: str = "Short"


def limpiar_directorio(ruta: str):
    try:
        shutil.rmtree(ruta, ignore_errors=True)
    finally:
        gc.collect()


def texto_es_seguro(texto: str) -> bool:
    if not texto:
        return True
    palabras = set(re.findall(r"[a-z0-9]+", texto.lower()))
    return len(palabras.intersection(BANNED_TERMS)) == 0


def coincide_tema(metadata: str, terminos_clave: list[str]) -> bool:
    if not terminos_clave:
        return True
    meta_low = metadata.lower()
    return any(t in meta_low for t in terminos_clave)


def descargar_streaming(url: str, destino: str, timeout: int = 35) -> bool:
    headers = {"User-Agent": USER_AGENT}
    try:
        with requests.get(url, headers=headers, stream=True, timeout=timeout) as r:
            if r.status_code != 200:
                return False
            ctype = r.headers.get("Content-Type", "").lower()
            if "text/html" in ctype or "application/json" in ctype:
                return False
            total = 0
            with open(destino, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)
                        total += len(chunk)
                        if total > 45 * 1024 * 1024:
                            return False
        return os.path.exists(destino) and os.path.getsize(destino) > 100_000
    except Exception:
        return False


def buscar_pixabay(query: str, api_key: str, terminos_clave: list[str]) -> list[str]:
    if not api_key or not query:
        return []
    urls = []
    try:
        params = {
            "key": api_key,
            "q": query,
            "video_type": "film",
            "safesearch": "true",
            "per_page": 25,
            "min_width": 720,
        }
        r = requests.get(PIXABAY_ENDPOINT, params=params, headers={"User-Agent": USER_AGENT}, timeout=12)
        if r.status_code != 200:
            return []
        hits = r.json().get("hits", [])
        random.shuffle(hits)
        for hit in hits:
            tags = hit.get("tags", "")
            if not texto_es_seguro(tags):
                continue
            if not coincide_tema(tags, terminos_clave):
                continue
            videos = hit.get("videos", {})
            for calidad in ("medium", "small", "large"):
                v_url = videos.get(calidad, {}).get("url")
                if v_url:
                    urls.append(v_url)
                    break
    except Exception:
        pass
    return urls


def buscar_nasa(query: str, terminos_clave: list[str]) -> list[str]:
    if not query:
        return []
    urls = []
    try:
        r = requests.get(
            NASA_ENDPOINT,
            params={"q": query, "media_type": "video"},
            headers={"User-Agent": USER_AGENT},
            timeout=12,
        )
        if r.status_code != 200:
            return []
        items = r.json().get("collection", {}).get("items", [])[:8]
        random.shuffle(items)
        for item in items:
            data = (item.get("data") or [{}])[0]
            meta = f"{data.get('title', '')} {data.get('description', '')}"
            if not texto_es_seguro(meta):
                continue
            if not coincide_tema(meta, terminos_clave):
                continue
            href = item.get("href")
            if not href:
                continue
            ar = requests.get(href, headers={"User-Agent": USER_AGENT}, timeout=10)
            if ar.status_code != 200:
                continue
            archivos = ar.json()
            elegido = next(
                (u for u in archivos if isinstance(u, str) and u.endswith("~medium.mp4")),
                None,
            )
            if not elegido:
                elegido = next(
                    (
                        u
                        for u in archivos
                        if isinstance(u, str)
                        and u.endswith(".mp4")
                        and "~orig" not in u
                        and "~large" not in u
                    ),
                    None,
                )
            if elegido:
                urls.append(elegido)
                if len(urls) >= 4:
                    break
    except Exception:
        pass
    return urls


def buscar_wikimedia(query: str, terminos_clave: list[str]) -> list[str]:
    if not query:
        return []
    urls = []
    try:
        params = {
            "action": "query",
            "format": "json",
            "generator": "search",
            "gsrsearch": f"filetype:video {query}",
            "gsrnamespace": 6,
            "gsrlimit": 20,
            "prop": "imageinfo",
            "iiprop": "url|size|mime",
        }
        r = requests.get(
            WIKIMEDIA_ENDPOINT,
            params=params,
            headers={"User-Agent": USER_AGENT},
            timeout=12,
        )
        if r.status_code != 200:
            return []
        pages = list(r.json().get("query", {}).get("pages", {}).values())
        random.shuffle(pages)
        for page in pages:
            title = page.get("title", "")
            if not texto_es_seguro(title):
                continue
            if not coincide_tema(title, terminos_clave):
                continue
            info = (page.get("imageinfo") or [{}])[0]
            mime = info.get("mime", "")
            size = info.get("size", 0)
            v_url = info.get("url", "")
            if ("video/" in mime) and v_url and 200_000 <= size <= 40_000_000:
                urls.append(v_url)
    except Exception:
        pass
    return urls


def obtener_clips_multifuente(
    queries: list[str], api_key: str, temp_dir: str, necesarios: int = 5
) -> list[str]:
    candidatos = []
    vistas = set()

    for q in queries:
        q_limpia = re.sub(r"[^a-zA-Z0-9\s]", " ", q).strip()
        if not q_limpia or not texto_es_seguro(q_limpia):
            continue

        terminos_clave = [w.lower() for w in q_limpia.split() if len(w) >= 4]

        # Buscamos estrictamente clips cuyas etiquetas/titulos coincidan con el sujeto
        pix = buscar_pixabay(q_limpia, api_key, terminos_clave)
        wiki = buscar_wikimedia(q_limpia, terminos_clave)
        nasa = buscar_nasa(q_limpia, terminos_clave)

        for u in pix + wiki + nasa:
            if u not in vistas:
                vistas.add(u)
                candidatos.append(u)

        # Si aun hay menos de 3 clips, buscamos solo por el sujeto principal (primera palabra) manteniendo el filtro estricto
        if len(candidatos) < 3 and terminos_clave:
            sujeto = terminos_clave[0]
            for u in buscar_pixabay(sujeto, api_key, [sujeto]) + buscar_wikimedia(sujeto, [sujeto]):
                if u not in vistas:
                    vistas.add(u)
                    candidatos.append(u)

    # Respaldo solo si el tema devolvio 0 resultados reales en las 3 plataformas
    if len(candidatos) == 0:
        for respaldo in ("deep ocean coral", "forest trees", "night sky stars"):
            for u in buscar_pixabay(respaldo, api_key, []):
                if u not in vistas:
                    vistas.add(u)
                    candidatos.append(u)

    descargados = []
    for idx, url in enumerate(candidatos):
        if len(descargados) >= necesarios:
            break
        destino = os.path.join(temp_dir, f"raw_{idx}.mp4")
        if descargar_streaming(url, destino):
            descargados.append(destino)

    if not descargados:
        raise HTTPException(
            status_code=502,
            detail=f"Sin clips descargables (candidatos={len(candidatos)}, key_ok={bool(api_key)}).",
        )

    # Reutilizamos unicamente los clips exactos descargados del tema (sin meter relleno aleatorio)
    while len(descargados) < necesarios:
        descargados.append(descargados[len(descargados) % len(descargados)])

    return descargados


def formato_tiempo_ass(segundos: float) -> str:
    segundos = max(0.0, segundos)
    h = int(segundos // 3600)
    m = int((segundos % 3600) // 60)
    s = segundos % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def limpiar_palabra(palabra: str) -> str:
    return re.sub(r"[^\wáéíóúüñÁÉÍÓÚÜÑ]", "", palabra).lower()


def es_candidata_clave(palabra: str) -> bool:
    limpia = limpiar_palabra(palabra)
    if len(limpia) < 6:
        return False
    return limpia not in STOPWORDS_ES


def calcular_tiempos_respaldo(texto: str, duracion_total: float) -> list[dict]:
    tokens = [t for t in texto.split() if t.strip()]
    if not tokens:
        return []
    pesos = [max(2, len(re.sub(r"[^\w]", "", t))) for t in tokens]
    suma_pesos = float(sum(pesos))
    t_actual = 0.0
    resultado = []
    for tok, peso in zip(tokens, pesos):
        dur = (peso / suma_pesos) * duracion_total
        resultado.append({
            "word": tok,
            "start": t_actual,
            "end": t_actual + dur,
        })
        t_actual += dur
    return resultado


def generar_subtitulos_ass(palabras_tiempos: list[dict], ruta_ass: str):
    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,56,&H00FFFFFF,&H0000E5FF,&H00000000,&HAA000000,-1,0,0,0,100,100,0,0,1,4,2,2,55,55,260,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    bloques = []
    grupo = []
    chars_acumulados = 0

    for item in palabras_tiempos:
        w = item["word"].strip()
        if not w:
            continue
        if grupo and (len(grupo) >= 3 or chars_acumulados + len(w) > 19):
            bloques.append(grupo)
            grupo = []
            chars_acumulados = 0
        grupo.append(item)
        chars_acumulados += len(w) + 1
    if grupo:
        bloques.append(grupo)

    eventos = []
    for i, b in enumerate(bloques):
        inicio = b[0]["start"]
        if i + 1 < len(bloques):
            fin = max(b[-1]["end"], bloques[i + 1][0]["start"])
        else:
            fin = b[-1]["end"] + 0.15

        # Elegir MAXIMO 1 palabra clave por linea (la mas larga entre las candidatas)
        idx_destacado = -1
        mejor_len = 0
        for idx_tok, token in enumerate(b):
            if es_candidata_clave(token["word"]):
                l = len(limpiar_palabra(token["word"]))
                if l > mejor_len:
                    mejor_len = l
                    idx_destacado = idx_tok

        partes = []
        for idx_tok, token in enumerate(b):
            txt = token["word"].replace("{", "").replace("}", "")
            if idx_tok == idx_destacado:
                partes.append(r"{\c&H00E5FF&}" + txt + r"{\c&HFFFFFF&}")
            else:
                partes.append(txt)
        linea = " ".join(partes)
        eventos.append(
            f"Dialogue: 0,{formato_tiempo_ass(inicio)},{formato_tiempo_ass(fin)},Default,,0,0,0,,{linea}"
        )

    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write(header + "\n".join(eventos) + "\n")


async def sintetizar_voz_y_tiempos(texto: str, voz: str, ruta_audio: str) -> list[dict]:
    voz_final = voz.strip() if voz and voz.strip() else "es-MX-JorgeNeural"
    communicate = edge_tts.Communicate(texto, voice=voz_final, rate="+8%")
    palabras = []
    with open(ruta_audio, "wb") as f:
        async for chunk in communicate.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                inicio = chunk["offset"] / 10_000_000.0
                duracion = chunk["duration"] / 10_000_000.0
                palabras.append({
                    "word": chunk["text"],
                    "start": inicio,
                    "end": inicio + duracion,
                })
    return palabras


def generar_fondo_ambiental(ruta_wav: str, duracion: float):
    # Pad ambiental suave y calido con pulso grave lento (sin saltos agudos tipo pitido)
    sample_rate = 22050
    total_samples = int(sample_rate * duracion)
    bar_sec = 2.0  # cambio de acorde cada 2 segundos, transicion suave
    chords = [
        (110.0, 164.81),  # Am (A2 + E3)
        (87.31, 130.81),  # F  (F2 + C3)
        (130.81, 196.00), # C  (C3 + G3)
        (98.00, 146.83),  # G  (G2 + D3)
    ]

    with wave.open(ruta_wav, "w") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)

        chunk_size = 4096
        for start_idx in range(0, total_samples, chunk_size):
            buf = bytearray()
            end_idx = min(start_idx + chunk_size, total_samples)
            for i in range(start_idx, end_idx):
                t = i / sample_rate
                bar_idx = int(t / bar_sec) % 4
                bar_pos = (t % bar_sec) / bar_sec

                # Envolvente suave sin ataques bruscos (fade in / fade out en cada acorde)
                env = math.sin(math.pi * bar_pos) ** 0.6
                f1, f2 = chords[bar_idx]

                pad = (
                    math.sin(2.0 * math.pi * f1 * t) * 0.28
                    + math.sin(2.0 * math.pi * f2 * t) * 0.16
                ) * env

                # Pulso de bombo muy suave cada 0.5s
                beat_pos = (t % 0.5) / 0.5
                kick = math.sin(2.0 * math.pi * 55.0 * t) * math.exp(-10.0 * beat_pos) * 0.25

                val = max(-0.85, min(0.85, pad + kick))
                buf.extend(struct.pack("<h", int(val * 32767)))
            wf.writeframes(buf)


def obtener_duracion_audio(ruta_audio: str) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", ruta_audio
    ]
    out = subprocess.check_output(cmd, text=True).strip()
    return float(out)


@app.get("/")
def health():
    return {"status": "ok", "endpoints": [PIXABAY_ENDPOINT, NASA_ENDPOINT, WIKIMEDIA_ENDPOINT]}


@app.post("/crear-video")
async def crear_video(req: VideoRequest, background_tasks: BackgroundTasks):
    guion = (req.texto or req.guion).strip()
    if not guion:
        raise HTTPException(status_code=400, detail="El guion esta vacio.")

    api_key = req.pixabay_key.strip() if req.pixabay_key and req.pixabay_key.strip() else ENV_PIXABAY_KEY

    temp_dir = tempfile.mkdtemp(prefix="short_")
    try:
        ruta_voz = os.path.join(temp_dir, "voz.mp3")
        palabras = await sintetizar_voz_y_tiempos(guion, req.voz, ruta_voz)
        dur_voz = obtener_duracion_audio(ruta_voz)

        if not palabras:
            palabras = calcular_tiempos_respaldo(guion, dur_voz)

        dur_total = dur_voz + 0.25

        ruta_ass = os.path.join(temp_dir, "subs.ass")
        generar_subtitulos_ass(palabras, ruta_ass)

        ruta_musica = os.path.join(temp_dir, "beat.wav")
        generar_fondo_ambiental(ruta_musica, dur_total)

        queries = [q.strip() for q in (req.keywords, req.escena1, req.escena2) if q and q.strip()]
        if not queries:
            queries = ["nature wildlife"]

        num_clips = 5
        clips = obtener_clips_multifuente(queries, api_key, temp_dir, necesarios=num_clips)

        dur_clip = dur_total / float(num_clips)
        segmentos = []
        for idx, clip_in in enumerate(clips[:num_clips]):
            seg_out = os.path.join(temp_dir, f"seg_{idx}.mp4")
            # Si se reutiliza un clip, arrancamos 2.5s mas adelante para mostrar otra parte de la toma
            offset_inicio = 2.5 if clips[:idx].count(clip_in) > 0 else 0.0
            cmd_seg = [
                "ffmpeg", "-y", "-threads", "1",
                "-ss", f"{offset_inicio:.2f}",
                "-stream_loop", "-1", "-i", clip_in,
                "-t", f"{dur_clip:.3f}",
                "-vf", "crop=iw*0.94:ih*0.94,scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,setsar=1,fps=24",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-pix_fmt", "yuv420p", "-an", seg_out
            ]
            subprocess.run(cmd_seg, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            segmentos.append(seg_out)

        lista_concat = os.path.join(temp_dir, "concat.txt")
        with open(lista_concat, "w", encoding="utf-8") as f:
            for s in segmentos:
                f.write(f"file '{os.path.basename(s)}'\n")

        subprocess.run(
            ["ffmpeg", "-y", "-threads", "1", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "base.mp4"],
            cwd=temp_dir, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )

        video_final = os.path.join(temp_dir, "short_final.mp4")
        cmd_final = [
            "ffmpeg", "-y", "-threads", "1",
            "-i", "base.mp4",
            "-i", "voz.mp3",
            "-i", "beat.wav",
            "-filter_complex",
            "[0:v]scale=1080:1920:flags=bilinear,subtitles=subs.ass:fontsdir=/usr/share/fonts[v];"
            "[1:a]apad=pad_dur=0.25,volume=1.35[voz];"
            "[2:a]volume=0.32[mus];"
            "[voz][mus]amix=inputs=2:duration=first:dropout_transition=0[a]",
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "ultrafast", "-crf", "24",
            "-c:a", "aac", "-b:a", "128k",
            "-movflags", "+faststart",
            "short_final.mp4"
        ]
        subprocess.run(cmd_final, cwd=temp_dir, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        gc.collect()
        background_tasks.add_task(limpiar_directorio, temp_dir)
        return FileResponse(video_final, media_type="video/mp4", filename="short.mp4")

    except HTTPException:
        limpiar_directorio(temp_dir)
        raise
    except Exception as e:
        limpiar_directorio(temp_dir)
        raise HTTPException(status_code=500, detail=str(e))
