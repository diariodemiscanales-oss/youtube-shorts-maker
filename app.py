import gc
import json
import os
import random
import re
import shutil
import subprocess
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional

import edge_tts
import httpx
from fastapi import BackgroundTasks, FastAPI
from fastapi.responses import JSONResponse
from pydantic import BaseModel

app = FastAPI(title="YouTube Shorts Maker v3.5", version="3.5.0")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

STOPWORDS_ES = {
    "EL", "LA", "LOS", "LAS", "UN", "UNA", "UNOS", "UNAS", "DE", "DEL",
    "AL", "A", "EN", "CON", "POR", "PARA", "SIN", "SOBRE", "ENTRE", "HASTA",
    "DESDE", "Y", "E", "O", "U", "QUE", "SE", "SU", "SUS", "ES", "SON",
    "FUE", "ERA", "COMO", "MAS", "PERO", "SI", "NO", "LO", "LE", "LES",
    "ME", "TE", "NOS", "ESTE", "ESTA", "ESTOS", "ESTAS", "ESE", "ESA",
    "AQUEL", "AQUELLA", "TODO", "TODA", "TODOS", "TODAS", "MUY", "TAN",
    "YA", "AUN", "HAY", "SER", "ESTAR", "TENER", "HACER", "PODER"
}

PALABRAS_BLOQUEADAS = {
    "weapon", "gun", "rifle", "blood", "gore", "war", "kill", "death",
    "murder", "explosion", "bomb", "army", "soldier", "cartoon", "anime",
    "animation", "3d", "render", "illustration", "vector", "drawing",
    "woman", "man", "girl", "boy", "person", "people", "face", "portrait",
    "crowd", "selfie", "model", "couple", "family", "child", "baby"
}

# Lista blanca estricta de voces neuronales expresivas (bloquea voces metálicas/robóticas)
VOCES_NATURALES_PERMITIDAS = {
    "es-MX-JorgeNeural",
    "es-MX-DaliaNeural",
    "es-ES-AlvaroNeural",
    "es-ES-ElviraNeural",
    "es-AR-TomasNeural",
    "es-AR-ElenaNeural"
}

VOCES_POR_CANAL = {
    "historia_misterios": "es-MX-JorgeNeural",
    "supervivencia_prep": "es-ES-AlvaroNeural",
    "espacio_astronomia": "es-AR-TomasNeural",
    "ciencia_cuerpo_mente": "es-MX-DaliaNeural",
    "ia_negocios": "es-MX-JorgeNeural"
}


def validar_voz_natural(voz_solicitada: Optional[str], canal: Optional[str] = None) -> str:
    default_canal = VOCES_POR_CANAL.get((canal or "").strip().lower(), "es-MX-JorgeNeural")
    if not voz_solicitada:
        return default_canal
    limpia = voz_solicitada.strip()
    for permitida in VOCES_NATURALES_PERMITIDAS:
        if permitida.lower() == limpia.lower():
            return permitida
    print(f"[VOZ] Voz '{limpia}' bloqueada por ser poco natural. Usando '{default_canal}'.")
    return default_canal


class EscenaItem(BaseModel):
    texto: str
    busqueda_video: Optional[str] = None
    keywords: Optional[List[str]] = None


class VideoItem(BaseModel):
    texto: Optional[str] = None
    escenas: Optional[List[EscenaItem]] = None
    keywords: Optional[List[str]] = None
    query: Optional[str] = None
    pixabay_key: Optional[str] = None
    voz: Optional[str] = None
    musica: Optional[str] = None
    titulo: Optional[str] = None
    descripcion: Optional[str] = None
    tags: Optional[List[str]] = None
    canal: Optional[str] = None
    youtube_client_id: Optional[str] = None
    youtube_client_secret: Optional[str] = None
    youtube_refresh_token: Optional[str] = None


class LoteRequest(BaseModel):
    videos: Optional[List[VideoItem]] = None
    texto: Optional[str] = None
    escenas: Optional[List[EscenaItem]] = None
    keywords: Optional[List[str]] = None
    query: Optional[str] = None
    pixabay_key: Optional[str] = None
    voz: Optional[str] = None
    musica: Optional[str] = None
    titulo: Optional[str] = None
    descripcion: Optional[str] = None
    tags: Optional[List[str]] = None
    canal: Optional[str] = None
    youtube_client_id: Optional[str] = None
    youtube_client_secret: Optional[str] = None
    youtube_refresh_token: Optional[str] = None


def listar_mp3_disponibles() -> List[str]:
    archivos: List[str] = []
    try:
        for root, dirs, files in os.walk(BASE_DIR):
            dirs[:] = [d for d in dirs if not d.startswith(".") and d != "__pycache__"]
            for f in sorted(files):
                if f.lower().endswith(".mp3"):
                    ruta_completa = os.path.join(root, f)
                    ruta_relativa = os.path.relpath(ruta_completa, BASE_DIR).replace("\\", "/")
                    archivos.append(ruta_relativa)
    except Exception as e:
        print(f"[AUDIO] Error listando MP3 en {BASE_DIR}: {e}")
    return sorted(archivos)


def seleccionar_musica(nombre_solicitado: Optional[str], canal: Optional[str] = None) -> Optional[str]:
    disponibles = listar_mp3_disponibles()
    if not disponibles:
        print("[AUDIO] No se encontraron archivos .mp3 en el repositorio.")
        return None

    if nombre_solicitado:
        limpio = nombre_solicitado.strip().replace("\\", "/")
        for rel in disponibles:
            if (
                rel.lower() == limpio.lower()
                or os.path.basename(rel).lower() == limpio.lower()
                or os.path.basename(rel).lower() == f"{limpio.lower()}.mp3"
            ):
                print(f"[AUDIO] Música seleccionada por payload: {rel}")
                return os.path.join(BASE_DIR, rel)
        en_carpeta = [rel for rel in disponibles if limpio.lower() in rel.lower()]
        if en_carpeta:
            elegida = random.choice(en_carpeta)
            print(f"[AUDIO] Música seleccionada por coincidencia '{limpio}': {elegida}")
            return os.path.join(BASE_DIR, elegida)

    if canal:
        canal_limpio = canal.strip().lower()
        en_canal = [rel for rel in disponibles if canal_limpio in rel.lower()]
        if en_canal:
            elegida = random.choice(en_canal)
            print(f"[AUDIO] Música seleccionada para canal '{canal}': {elegida}")
            return os.path.join(BASE_DIR, elegida)

    elegida = random.choice(disponibles)
    print(f"[AUDIO] Música aleatoria seleccionada: {elegida}")
    return os.path.join(BASE_DIR, elegida)


def resolver_credenciales_youtube(
    canal: Optional[str],
    item: VideoItem,
    defaults: LoteRequest
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    cid = item.youtube_client_id or defaults.youtube_client_id
    csec = item.youtube_client_secret or defaults.youtube_client_secret
    rtok = item.youtube_refresh_token or defaults.youtube_refresh_token

    if canal:
        sufijo = re.sub(r"[^A-Z0-9]", "_", canal.strip().upper())
        cid = cid or os.getenv(f"YOUTUBE_CLIENT_ID_{sufijo}")
        csec = csec or os.getenv(f"YOUTUBE_CLIENT_SECRET_{sufijo}")
        rtok = rtok or os.getenv(f"YOUTUBE_REFRESH_TOKEN_{sufijo}")

    cid = cid or os.getenv("YOUTUBE_CLIENT_ID")
    csec = csec or os.getenv("YOUTUBE_CLIENT_SECRET")
    rtok = rtok or os.getenv("YOUTUBE_REFRESH_TOKEN")
    return cid, csec, rtok


def preparar_texto_entonacion(texto: str) -> str:
    t = re.sub(r"\.{2,}", ".", texto)
    t = re.sub(r"\s+", " ", t).strip()
    partes = t.split("?")
    if len(partes) > 1:
        reconstruidas = []
        for frag in partes[:-1]:
            frag_limpio = frag.strip()
            if "¿" not in frag_limpio:
                ultimo_punto = frag_limpio.rfind(".")
                if ultimo_punto != -1:
                    antes = frag_limpio[:ultimo_punto + 1].strip()
                    pregunta = frag_limpio[ultimo_punto + 1:].strip()
                    if pregunta:
                        pregunta = pregunta[0].lower() + pregunta[1:]
                    frag_limpio = f"{antes} ¿{pregunta}"
                else:
                    if frag_limpio:
                        frag_limpio = frag_limpio[0].lower() + frag_limpio[1:]
                    frag_limpio = f"¿{frag_limpio}"
            reconstruidas.append(frag_limpio + "?")
        if partes[-1].strip():
            reconstruidas.append(partes[-1].strip())
        t = " ".join(reconstruidas)

    t = re.sub(r"\s+", " ", t).strip()
    return t


def dividir_narracion_y_pregunta(texto_prosodia: str) -> tuple[str, str]:
    match = re.search(r"(¿[^?]+\?)\s*$", texto_prosodia)
    if match:
        pregunta = match.group(1).strip()
        cuerpo = texto_prosodia[:match.start()].strip()
        return cuerpo, pregunta
    return texto_prosodia, ""


async def generar_voz_edge(texto: str, voz: str, salida_mp3: str, work_dir: str) -> None:
    voz_final = validar_voz_natural(voz)
    texto_prosodia = preparar_texto_entonacion(texto)
    cuerpo, pregunta = dividir_narracion_y_pregunta(texto_prosodia)

    if cuerpo and pregunta:
        parte1_mp3 = os.path.join(work_dir, "voz_parte1.mp3")
        parte2_mp3 = os.path.join(work_dir, "voz_parte2.mp3")
        silencio_mp3 = os.path.join(work_dir, "pausa.mp3")

        comm1 = edge_tts.Communicate(
            text=cuerpo,
            voice=voz_final,
            rate="+11%",
            pitch="+0Hz"
        )
        await comm1.save(parte1_mp3)

        comm2 = edge_tts.Communicate(
            text=pregunta,
            voice=voz_final,
            rate="+3%",
            pitch="+4Hz"
        )
        await comm2.save(parte2_mp3)

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi",
                "-i", "anullsrc=r=24000:cl=mono",
                "-t", "0.28",
                "-c:a", "libmp3lame",
                "-b:a", "64k",
                silencio_mp3
            ],
            capture_output=True,
            text=True,
            check=True
        )

        subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", parte1_mp3,
                "-i", silencio_mp3,
                "-i", parte2_mp3,
                "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[aout]",
                "-map", "[aout]",
                "-c:a", "libmp3lame",
                "-b:a", "128k",
                salida_mp3
            ],
            capture_output=True,
            text=True,
            check=True
        )
    else:
        comunicador = edge_tts.Communicate(
            text=texto_prosodia,
            voice=voz_final,
            rate="+10%",
            pitch="+1Hz"
        )
        await comunicador.save(salida_mp3)


def obtener_duracion_media(ruta_archivo: str) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        ruta_archivo
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return float(res.stdout.strip())


def formatear_tiempo_ass(segundos: float) -> str:
    if segundos < 0:
        segundos = 0.0
    horas = int(segundos // 3600)
    minutos = int((segundos % 3600) // 60)
    segs = int(segundos % 60)
    centesimas = int(round((segundos - int(segundos)) * 100))
    if centesimas >= 100:
        segs += 1
        centesimas = 0
    return f"{horas}:{minutos:02d}:{segs:02d}.{centesimas:02d}"


def generar_subtitulos_ass(texto_original: str, duracion_total: float, ruta_ass: str) -> None:
    limpio = re.sub(r"\s+", " ", texto_original).strip()
    palabras_raw = limpio.split(" ")
    palabras = [p for p in palabras_raw if p.strip()]
    if not palabras:
        palabras = ["SHORTS"]

    bloques: List[List[str]] = []
    idx = 0
    while idx < len(palabras):
        restantes = len(palabras) - idx
        paso = 3 if restantes >= 3 else restantes
        if paso == 3 and any(len(w) > 11 for w in palabras[idx:idx + 3]):
            paso = 2
        bloques.append(palabras[idx:idx + paso])
        idx += paso

    pesos = [sum(max(len(re.sub(r"[^\w]", "", w)), 2) for w in b) for b in bloques]
    peso_total = sum(pesos) or 1

    encabezado = """[Script Info]
Title: Shorts Dynamic Subtitles
ScriptType: v4.00+
WrapStyle: 0
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,78,&H00FFFFFF&,&H0000FFFF&,&H00000000&,&H80000000&,-1,0,0,0,100,100,1,0,1,5,2,2,60,60,340,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""

    lineas_eventos: List[str] = []
    tiempo_actual = 0.0

    for i, bloque in enumerate(bloques):
        proporcion = pesos[i] / peso_total
        dur_bloque = duracion_total * proporcion
        inicio = tiempo_actual
        fin = duracion_total if i == len(bloques) - 1 else (tiempo_actual + dur_bloque)
        tiempo_actual = fin

        indice_destacado = -1
        mayor_longitud = 0
        for j, palabra in enumerate(bloque):
            solo_letras = re.sub(r"[^\wÁÉÍÓÚÑáéíóúñ]", "", palabra).upper()
            if solo_letras not in STOPWORDS_ES and len(solo_letras) > mayor_longitud:
                mayor_longitud = len(solo_letras)
                indice_destacado = j

        if indice_destacado == -1:
            indice_destacado = len(bloque) - 1

        partes_formateadas: List[str] = []
        for j, palabra in enumerate(bloque):
            p_upper = palabra.upper().replace("{", "").replace("}", "")
            if j == indice_destacado:
                partes_formateadas.append(r"{\c&H0000FFFF&}" + p_upper + r"{\c&H00FFFFFF&}")
            else:
                partes_formateadas.append(p_upper)

        texto_linea = " ".join(partes_formateadas)
        t_ini = formatear_tiempo_ass(inicio)
        t_fin = formatear_tiempo_ass(fin)
        lineas_eventos.append(f"Dialogue: 0,{t_ini},{t_fin},Default,,0,0,0,,{texto_linea}")

    with open(ruta_ass, "w", encoding="utf-8") as f:
        f.write(encabezado + "\n".join(lineas_eventos) + "\n")


def es_contenido_seguro(tags_o_titulo: str) -> bool:
    texto_lower = tags_o_titulo.lower()
    tokens = set(re.findall(r"[a-z0-9]+", texto_lower))
    return len(tokens.intersection(PALABRAS_BLOQUEADAS)) == 0


async def buscar_urls_clips(
    client: httpx.AsyncClient,
    keywords: List[str],
    pixabay_key: Optional[str],
    cantidad_objetivo: int = 12
) -> List[str]:
    urls_encontradas: List[str] = []
    terminos_unicos: List[str] = []
    for k in keywords:
        limpio = (k or "").strip()
        if limpio and limpio.lower() not in [t.lower() for t in terminos_unicos]:
            terminos_unicos.append(limpio)

    if not terminos_unicos:
        terminos_unicos = ["nature landscape", "universe space", "ocean waves", "earth aerial"]

    key_final = (pixabay_key or os.getenv("PIXABAY_API_KEY") or "").strip()
    por_termino = max(3, (cantidad_objetivo + len(terminos_unicos) - 1) // len(terminos_unicos))

    if key_final:
        for termino in terminos_unicos:
            if len(urls_encontradas) >= cantidad_objetivo:
                break
            q_encoded = urllib.parse.quote_plus(termino)
            url_api = (
                "https://pixabay.com/api/videos/"
                f"?key={key_final}&q={q_encoded}&orientation=vertical&safesearch=true&per_page=20"
            )
            try:
                resp = await client.get(url_api, timeout=20.0)
                if resp.status_code == 200:
                    data = resp.json()
                    hits = data.get("hits", [])
                    random.shuffle(hits)
                    agregados_termino = 0
                    for hit in hits:
                        tags = str(hit.get("tags", ""))
                        if not es_contenido_seguro(tags):
                            continue
                        videos_dict = hit.get("videos", {})
                        cand = (
                            videos_dict.get("medium", {}).get("url")
                            or videos_dict.get("small", {}).get("url")
                            or videos_dict.get("large", {}).get("url")
                        )
                        if cand and cand not in urls_encontradas:
                            urls_encontradas.append(cand)
                            agregados_termino += 1
                        if agregados_termino >= por_termino or len(urls_encontradas) >= cantidad_objetivo:
                            break
            except Exception as e:
                print(f"[CLIPS] Error Pixabay con '{termino}': {e}")

    if len(urls_encontradas) < cantidad_objetivo:
        consultas_nasa = terminos_unicos + ["earth from space", "nebula", "planet", "sun solar"]
        for termino in consultas_nasa:
            if len(urls_encontradas) >= cantidad_objetivo:
                break
            q_encoded = urllib.parse.quote_plus(termino)
            url_nasa = f"https://images-api.nasa.gov/search?q={q_encoded}&media_type=video"
            try:
                resp = await client.get(url_nasa, timeout=20.0)
                if resp.status_code == 200:
                    items = resp.json().get("collection", {}).get("items", [])
                    random.shuffle(items)
                    for item in items[:10]:
                        data_list = item.get("data", [])
                        meta = data_list[0] if data_list else {}
                        desc = f"{meta.get('title', '')} {meta.get('description', '')}"
                        if not es_contenido_seguro(desc):
                            continue
                        href_coleccion = item.get("href")
                        if not href_coleccion:
                            continue
                        col_resp = await client.get(href_coleccion, timeout=15.0)
                        if col_resp.status_code == 200:
                            archivos = col_resp.json()
                            mp4s = [
                                u for u in archivos
                                if isinstance(u, str)
                                and u.lower().endswith(".mp4")
                                and (
                                    "medium" in u.lower()
                                    or "small" in u.lower()
                                    or "mobile" in u.lower()
                                    or "orig" in u.lower()
                                )
                            ]
                            mp4s.sort(key=lambda x: 0 if ("medium" in x.lower() or "small" in x.lower()) else 1)
                            if mp4s and mp4s[0] not in urls_encontradas:
                                urls_encontradas.append(mp4s[0])
                        if len(urls_encontradas) >= cantidad_objetivo:
                            break
            except Exception as e:
                print(f"[CLIPS] Error NASA con '{termino}': {e}")

    return urls_encontradas[:cantidad_objetivo]


async def descargar_archivo(client: httpx.AsyncClient, url: str, destino: str) -> bool:
    try:
        async with client.stream("GET", url, timeout=30.0, follow_redirects=True) as resp:
            if resp.status_code != 200:
                return False
            with open(destino, "wb") as f:
                async for chunk in resp.aiter_bytes(chunk_size=65536):
                    f.write(chunk)
        return os.path.isfile(destino) and os.path.getsize(destino) > 10000
    except Exception as e:
        print(f"[DOWNLOAD] Error descargando {url}: {e}")
        return False


def normalizar_y_recortar_clip(entrada: str, salida: str, duracion_clip: float, indice_clip: int) -> bool:
    dur_orig = 0.0
    try:
        dur_orig = obtener_duracion_media(entrada)
    except Exception:
        dur_orig = 0.0

    inicio_ss = 0.0
    if dur_orig > (duracion_clip + 2.5):
        max_offset = max(0.5, dur_orig - duracion_clip - 0.5)
        inicio_ss = min(max_offset, 1.0 + (indice_clip % 3) * 0.8)

    vf = (
        "setpts=0.87*PTS,"
        "scale=1166:2074:force_original_aspect_ratio=increase,"
        "crop=1080:1920,fps=30,setsar=1,format=yuv420p"
    )
    cmd = [
        "ffmpeg", "-y",
        "-ss", f"{inicio_ss:.2f}",
        "-i", entrada,
        "-t", f"{duracion_clip:.3f}",
        "-vf", vf,
        "-an",
        "-c:v", "libx264",
        "-preset", "ultrafast",
        "-crf", "26",
        "-threads", "1",
        salida
    ]
    res = subprocess.run(cmd, capture_output=True, text=True)
    return res.returncode == 0 and os.path.isfile(salida)


def escapar_ruta_ffmpeg_subtitulos(ruta: str) -> str:
    r = ruta.replace("\\", "/")
    r = r.replace(":", "\\:")
    r = r.replace("'", "\\'")
    return r


def subir_a_youtube(
    ruta_video: str,
    titulo: str,
    descripcion: str,
    tags: List[str],
    client_id: str,
    client_secret: str,
    refresh_token: str,
    canal_label: str = ""
) -> Optional[str]:
    try:
        token_resp = httpx.post(
            "https://oauth2.googleapis.com/token",
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "grant_type": "refresh_token"
            },
            timeout=20.0
        )
        if token_resp.status_code != 200:
            print(f"[YOUTUBE {canal_label}] Error renovando token OAuth: {token_resp.text}")
            return None

        access_token = token_resp.json().get("access_token")
        if not access_token:
            print(f"[YOUTUBE {canal_label}] No se recibió access_token.")
            return None

        titulo_limpio = (titulo or "Short Automatizado #Shorts").strip()[:95]
        if "#shorts" not in titulo_limpio.lower():
            titulo_limpio = f"{titulo_limpio} #Shorts"[:100]

        metadata = {
            "snippet": {
                "title": titulo_limpio,
                "description": (descripcion or f"{titulo_limpio}\n\n#Shorts #YouTubeShorts").strip(),
                "tags": tags or ["Shorts", "YouTubeShorts"],
                "categoryId": "22"
            },
            "status": {
                "privacyStatus": "private",
                "selfDeclaredMadeForKids": False
            }
        }

        tamano_video = os.path.getsize(ruta_video)
        init_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(tamano_video),
            "X-Upload-Content-Type": "video/mp4"
        }

        init_resp = httpx.post(
            "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
            headers=init_headers,
            content=json.dumps(metadata),
            timeout=30.0
        )
        if init_resp.status_code not in (200, 201):
            print(f"[YOUTUBE {canal_label}] Error iniciando subida resumable: {init_resp.status_code} {init_resp.text}")
            return None

        upload_url = init_resp.headers.get("Location")
        if not upload_url:
            print(f"[YOUTUBE {canal_label}] Falta cabecera Location en respuesta resumable.")
            return None

        with open(ruta_video, "rb") as vf:
            video_bytes = vf.read()

        up_headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Length": str(tamano_video),
            "Content-Type": "video/mp4"
        }
        up_resp = httpx.put(
            upload_url,
            headers=up_headers,
            content=video_bytes,
            timeout=120.0
        )
        del video_bytes
        gc.collect()

        if up_resp.status_code in (200, 201):
            video_id = up_resp.json().get("id")
            print(f"[YOUTUBE {canal_label}] Video subido en estado private. ID: {video_id}")
            return video_id

        print(f"[YOUTUBE {canal_label}] Fallo en subida final: {up_resp.status_code} {up_resp.text}")
        return None
    except Exception as e:
        print(f"[YOUTUBE {canal_label}] Excepción subiendo video: {e}")
        return None


async def procesar_video_individual(item: VideoItem, defaults: LoteRequest, indice: int) -> None:
    canal_req = (item.canal or defaults.canal or "").strip()
    job_id = f"short_{indice}_{canal_req or 'general'}_{uuid.uuid4().hex[:6]}"
    work_dir = os.path.join("/tmp", job_id)
    os.makedirs(work_dir, exist_ok=True)
    print(f"\n[JOB {job_id}] Iniciando procesamiento secuencial...")

    try:
        partes_texto: List[str] = []
        keywords_escenas: List[str] = []

        if item.escenas and len(item.escenas) > 0:
            for esc in item.escenas:
                t_esc = (esc.texto or "").strip()
                if t_esc:
                    partes_texto.append(t_esc)
                if esc.busqueda_video and esc.busqueda_video.strip():
                    keywords_escenas.append(esc.busqueda_video.strip())
                if esc.keywords:
                    keywords_escenas.extend([k.strip() for k in esc.keywords if k and k.strip()])

        texto = (item.texto or " ".join(partes_texto)).strip()
        if not texto:
            print(f"[JOB {job_id}] Texto vacío, omitiendo.")
            return

        voz = validar_voz_natural(item.voz or defaults.voz, canal_req)
        pixabay_key = item.pixabay_key or defaults.pixabay_key
        musica_req = item.musica or defaults.musica

        keywords: List[str] = list(keywords_escenas)
        if item.keywords:
            keywords.extend([k.strip() for k in item.keywords if k and k.strip()])
        elif defaults.keywords:
            keywords.extend([k.strip() for k in defaults.keywords if k and k.strip()])

        if not keywords and (item.query or defaults.query):
            q_str = item.query or defaults.query or ""
            keywords = [k.strip() for k in q_str.split(",") if k.strip()]

        # 1. Generar voz Edge-TTS con prosodia separada y lista blanca natural
        ruta_voz = os.path.join(work_dir, "voz.mp3")
        await generar_voz_edge(texto, voz, ruta_voz, work_dir)
        duracion_voz = obtener_duracion_media(ruta_voz)
        duracion_total = duracion_voz + 0.35
        print(f"[JOB {job_id}] Voz ({voz}) generada: {duracion_voz:.2f}s (Total: {duracion_total:.2f}s)")

        # 2. Generar subtítulos .ass sincronizados
        ruta_ass = os.path.join(work_dir, "subtitulos.ass")
        generar_subtitulos_ass(texto, duracion_voz, ruta_ass)

        # 3. Cortes ultra-dinámicos cada ~1.55 segundos (12 clips distintos)
        duracion_objetivo_corte = 1.55
        clips_necesarios = max(8, int(round(duracion_total / duracion_objetivo_corte)))
        clips_necesarios = min(clips_necesarios, 16)
        duracion_corte = duracion_total / clips_necesarios

        async with httpx.AsyncClient() as client:
            urls_clips = await buscar_urls_clips(
                client=client,
                keywords=keywords,
                pixabay_key=pixabay_key,
                cantidad_objetivo=12
            )
            if not urls_clips:
                print(f"[JOB {job_id}] No se encontraron clips de video. Abortando job.")
                return

            clips_preparados: List[str] = []
            for idx_u, url_c in enumerate(urls_clips):
                raw_path = os.path.join(work_dir, f"raw_{idx_u}.mp4")
                norm_path = os.path.join(work_dir, f"norm_{idx_u}.mp4")
                ok_dl = await descargar_archivo(client, url_c, raw_path)
                if ok_dl:
                    ok_norm = normalizar_y_recortar_clip(raw_path, norm_path, duracion_corte, idx_u)
                    if ok_norm:
                        clips_preparados.append(norm_path)
                if os.path.exists(raw_path):
                    os.remove(raw_path)

        if not clips_preparados:
            print(f"[JOB {job_id}] Ningún clip pudo normalizarse.")
            return

        print(f"[JOB {job_id}] {len(clips_preparados)} clips listos a {duracion_corte:.2f}s por corte.")

        # 4. Concatenar clips
        lista_concat_path = os.path.join(work_dir, "concat.txt")
        with open(lista_concat_path, "w", encoding="utf-8") as cf:
            for c_idx in range(clips_necesarios):
                clip_elegido = clips_preparados[c_idx % len(clips_preparados)]
                cf.write(f"file '{clip_elegido}'\n")

        video_concat_path = os.path.join(work_dir, "video_concat.mp4")
        cmd_concat = [
            "ffmpeg", "-y",
            "-f", "concat",
            "-safe", "0",
            "-i", lista_concat_path,
            "-c", "copy",
            video_concat_path
        ]
        subprocess.run(cmd_concat, capture_output=True, text=True, check=True)

        # 5. Renderizado final en UN SOLO -filter_complex (Subtítulos .ass + Voz + Música audible a 0.26)
        ruta_musica = seleccionar_musica(musica_req, canal_req)
        video_final_path = os.path.join(work_dir, "short_final.mp4")
        ass_escapado = escapar_ruta_ffmpeg_subtitulos(ruta_ass)

        if ruta_musica and os.path.isfile(ruta_musica):
            filter_complex = (
                f"[0:v]subtitles='{ass_escapado}':fontsdir=/usr/share/fonts/truetype/dejavu[vout];"
                "[1:a]aresample=44100,volume=1.15[voz];"
                "[2:a]aresample=44100,volume=0.26[mus];"
                "[voz][mus]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
            )
            cmd_final = [
                "ffmpeg", "-y",
                "-i", video_concat_path,
                "-i", ruta_voz,
                "-stream_loop", "-1",
                "-i", ruta_musica,
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "25",
                "-c:a", "aac",
                "-b:a", "128k",
                "-t", f"{duracion_total:.3f}",
                "-threads", "1",
                video_final_path
            ]
        else:
            print(f"[JOB {job_id}] Renderizando sin música de fondo (no se halló archivo .mp3).")
            filter_complex = (
                f"[0:v]subtitles='{ass_escapado}':fontsdir=/usr/share/fonts/truetype/dejavu[vout];"
                "[1:a]aresample=44100,volume=1.15[aout]"
            )
            cmd_final = [
                "ffmpeg", "-y",
                "-i", video_concat_path,
                "-i", ruta_voz,
                "-filter_complex", filter_complex,
                "-map", "[vout]",
                "-map", "[aout]",
                "-c:v", "libx264",
                "-preset", "ultrafast",
                "-crf", "25",
                "-c:a", "aac",
                "-b:a", "128k",
                "-t", f"{duracion_total:.3f}",
                "-threads", "1",
                video_final_path
            ]

        res_final = subprocess.run(cmd_final, capture_output=True, text=True)
        if res_final.returncode != 0:
            print(f"[JOB {job_id}] Error FFmpeg final: {res_final.stderr}")
            return

        print(f"[JOB {job_id}] Render completado: {video_final_path} ({os.path.getsize(video_final_path)} bytes)")

        # 6. Subida a YouTube en privado buscando credenciales por canal o globales
        cid, csec, rtok = resolver_credenciales_youtube(canal_req, item, defaults)

        if cid and csec and rtok:
            titulo_vid = item.titulo or defaults.titulo or texto[:70]
            desc_vid = item.descripcion or defaults.descripcion or texto
            tags_vid = item.tags or defaults.tags or keywords or ["Shorts"]
            subir_a_youtube(
                ruta_video=video_final_path,
                titulo=titulo_vid,
                descripcion=desc_vid,
                tags=tags_vid,
                client_id=cid,
                client_secret=csec,
                refresh_token=rtok,
                canal_label=canal_req
            )
        else:
            print(f"[JOB {job_id}] Sin credenciales OAuth de YouTube para canal '{canal_req}'; omitiendo subida.")

    except Exception as e:
        print(f"[JOB {job_id}] Error crítico en procesamiento: {e}")
    finally:
        if os.path.exists(work_dir):
            shutil.rmtree(work_dir, ignore_errors=True)
        gc.collect()
        print(f"[JOB {job_id}] Carpeta temporal eliminada y RAM liberada.")


async def procesar_lote_en_segundo_plano(payload: LoteRequest) -> None:
    items: List[VideoItem] = []
    if payload.videos and len(payload.videos) > 0:
        items = payload.videos
    elif payload.texto or (payload.escenas and len(payload.escenas) > 0):
        items = [
            VideoItem(
                texto=payload.texto,
                escenas=payload.escenas,
                keywords=payload.keywords,
                query=payload.query,
                pixabay_key=payload.pixabay_key,
                voz=payload.voz,
                musica=payload.musica,
                titulo=payload.titulo,
                descripcion=payload.descripcion,
                tags=payload.tags,
                canal=payload.canal,
                youtube_client_id=payload.youtube_client_id,
                youtube_client_secret=payload.youtube_client_secret,
                youtube_refresh_token=payload.youtube_refresh_token
            )
        ]

    print(f"[LOTE] Iniciando lote secuencial de {len(items)} video(s)...")
    for idx, item in enumerate(items, start=1):
        await procesar_video_individual(item, payload, idx)
    print("[LOTE] Lote finalizado por completo.")


@app.get("/")
def health_check() -> Dict[str, Any]:
    mp3s = listar_mp3_disponibles()
    return {
        "status": "online",
        "version": "3.5.0",
        "base_dir": BASE_DIR,
        "voces_permitidas": sorted(VOCES_NATURALES_PERMITIDAS),
        "mp3_detectados": mp3s,
        "total_mp3": len(mp3s)
    }


@app.post("/crear-lote", status_code=202)
async def crear_lote(payload: LoteRequest, background_tasks: BackgroundTasks) -> JSONResponse:
    total = len(payload.videos) if payload.videos else (1 if (payload.texto or payload.escenas) else 0)
    if total == 0:
        return JSONResponse(
            status_code=400,
            content={"error": "Debes enviar 'videos' (lista) o 'texto'/'escenas' en el cuerpo JSON."}
        )

    background_tasks.add_task(procesar_lote_en_segundo_plano, payload)
    return JSONResponse(
        status_code=202,
        content={
            "status": "accepted",
            "mensaje": f"Lote recibido ({total} video(s)). Procesando secuencialmente en segundo plano.",
            "mp3_disponibles": listar_mp3_disponibles()
        }
    )
