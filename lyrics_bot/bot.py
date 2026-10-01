"""Bot de Telegram: recibe links de YouTube (o audios) y devuelve la letra de la canción."""
import asyncio
import logging
import os
import re
import json
import tempfile
import time
import urllib.parse

import httpx

import yt_dlp
from docx import Document
from docx.enum.text import WD_BREAK
from docx.shared import Pt
from faster_whisper import WhisperModel
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("lyrics_bot")

TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
MODEL_SIZE = os.environ.get("WHISPER_MODEL", "small")  # tiny/base/small/medium/large-v3
LANGUAGE = os.environ.get("WHISPER_LANG") or None  # ej. "es"; vacío = autodetectar
UA = "LyricsTelegramBot/1.0 (https://github.com/devjhonntorres/higgsfielddd)"
MAX_DURATION = int(os.environ.get("MAX_DURATION_SEC", "900"))
COOKIES_FILE = os.environ.get("YT_COOKIES_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cookies.txt"))

YT_RE = re.compile(
    r"https?://(?:www\.|m\.|music\.)?(?:youtube\.com/(?:watch\?[^\s]*v=|shorts/)|youtu\.be/)[\w\-]{11}[^\s]*"
)

model = WhisperModel(MODEL_SIZE, device="auto", compute_type="int8")
lock = asyncio.Lock()  # una transcripción a la vez (Whisper consume mucha CPU/RAM)


def download_audio(url: str, outdir: str) -> tuple[str, str]:
    opts = {
        "format": "bestaudio/best",
        "outtmpl": os.path.join(outdir, "audio.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        **({"cookiefile": COOKIES_FILE} if os.path.exists(COOKIES_FILE) else {}),
        "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3"}],
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
        if (info.get("duration") or 0) > MAX_DURATION:
            raise ValueError(f"El video dura más de {MAX_DURATION // 60} minutos.")
        ydl.download([url])
    return os.path.join(outdir, "audio.mp3"), info.get("title", "Sin título")


def transcribe(path: str) -> str:
    segments, _ = model.transcribe(path, language=LANGUAGE, vad_filter=True, beam_size=5)
    lines = [s.text.strip() for s in segments if s.text.strip()]
    return "\n".join(lines)


def http_json(url: str):
    for attempt in range(4):  # LRCLIB a veces responde 503 momentáneamente
        r = httpx.get(url, headers={"User-Agent": UA}, timeout=20, follow_redirects=True)
        if r.status_code not in (429, 502, 503) or attempt == 3:
            r.raise_for_status()
            return r.json()
        time.sleep(1.5 * (attempt + 1))


def clean_title(title: str) -> str:
    t = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", title)  # quita (Video Oficial), [Letra], etc.
    t = re.sub(r"(?i)\b(official|oficial|video|lyrics?|letra|audio|hd|4k|en vivo|live)\b", " ", t)
    return re.sub(r"\s+", " ", t.split("/")[0].split("|")[0]).strip(" -")


def lyrics_from_db(url: str) -> tuple[str, str]:
    """Plan B sin descargar: título por oEmbed y letra desde LRCLIB."""
    title = http_json("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url))["title"]
    q = clean_title(title)
    queries = [{"q": q}]
    if " - " in q:
        a, b = (x.strip() for x in q.split(" - ", 1))
        queries += [{"artist_name": a, "track_name": b}, {"artist_name": b, "track_name": a}, {"track_name": b}, {"track_name": a}]
    words = set(q.lower().split())
    for params in queries:
        results = [r for r in http_json("https://lrclib.net/api/search?" + urllib.parse.urlencode(params)) if r.get("plainLyrics")]
        if results:
            best = max(results, key=lambda r: len(words & set(f"{r['artistName']} {r['trackName']}".lower().split())))
            return f"{best['trackName']} — {best['artistName']} (de LRCLIB)", best["plainLyrics"]
    raise LookupError(f"No encontré la letra de «{title}» en la base de datos.")


def process(url: str) -> tuple[str, str]:
    try:
        return lyrics_from_db(url)
    except LookupError:
        pass
    except Exception:
        log.exception("Falló la búsqueda en LRCLIB")
    return transcribe_url(url)


def transcribe_url(url: str) -> tuple[str, str]:
    with tempfile.TemporaryDirectory() as tmp:
        audio, title = download_audio(url, tmp)
        return title, transcribe(audio)


async def send_long(update: Update, text: str) -> None:
    for i in range(0, len(text), 4000):  # límite de Telegram: 4096 caracteres
        await update.message.reply_text(text[i : i + 4000])


async def start(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "Mándame links de YouTube, o una nota de voz / audio / video con la canción, "
        "y te devuelvo la letra transcrita 🎵"
    )


def build_docx(songs: list[tuple[str, str]], path: str) -> None:
    """Un .docx listo para imprimir: cada canción en su propia página."""
    doc = Document()
    doc.styles["Normal"].font.size = Pt(12)
    for i, (title, lyrics) in enumerate(songs):
        if i:
            doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)
        doc.add_heading(title, level=1)
        for line in lyrics.splitlines():
            doc.add_paragraph(line).paragraph_format.space_after = Pt(0)
    doc.save(path)


async def send_docx(update: Update, songs: list[tuple[str, str]]) -> None:
    if not songs:
        return
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "letras.docx")
        build_docx(songs, path)
        with open(path, "rb") as f:
            await update.message.reply_document(f, filename="letras.docx", caption=f"📄 {len(songs)} letra(s) en Word para imprimir")


async def handle(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    urls = list(dict.fromkeys(YT_RE.findall(update.message.text or "")))
    if not urls:
        await update.message.reply_text("No encontré links de YouTube en tu mensaje.")
        return
    await update.message.reply_text(f"Recibí {len(urls)} link(s). Procesando… ⏳")
    songs: list[tuple[str, str]] = []
    for n, url in enumerate(urls, 1):
        try:
            async with lock:
                title, lyrics = await asyncio.to_thread(process, url)
            body = lyrics or "(No detecté voz en el audio)"
            await send_long(update, f"🎵 {n}/{len(urls)} — {title}\n\n{body}")
            if lyrics:
                songs.append((title, lyrics))
        except Exception as e:
            log.exception("Error con %s", url)
            await update.message.reply_text(f"❌ {n}/{len(urls)} {url}\nError: {e}")
    await send_docx(update, songs)


async def handle_media(update: Update, _: ContextTypes.DEFAULT_TYPE) -> None:
    m = update.message
    media = m.voice or m.audio or m.video or m.video_note or m.document
    if media.file_size and media.file_size > 20 * 1024 * 1024:
        await m.reply_text("El archivo pesa más de 20 MB (límite de Telegram para bots).")
        return
    await m.reply_text("Recibí el audio. Transcribiendo… ⏳")
    try:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "media")
            await (await media.get_file()).download_to_drive(path)
            async with lock:
                lyrics = await asyncio.to_thread(transcribe, path)
        title = getattr(media, "title", None) or "Audio"
        await send_long(update, f"🎵 {title}\n\n{lyrics or '(No detecté voz en el audio)'}")
        if lyrics:
            await send_docx(update, [(title, lyrics)])
    except Exception as e:
        log.exception("Error transcribiendo archivo")
        await m.reply_text(f"❌ Error: {e}")


async def receive_document(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    doc = update.message.document
    mime = doc.mime_type or ""
    if mime.startswith(("audio/", "video/")):
        await handle_media(update, ctx)
        return
    if not doc.file_name.lower().endswith(".txt"):
        await update.message.reply_text("Mándame el archivo cookies.txt exportado de YouTube.")
        return
    f = await doc.get_file()
    await f.download_to_drive(COOKIES_FILE)
    await update.message.delete()  # no dejar las cookies en el chat
    await update.effective_chat.send_message("🍪 Cookies guardadas. Ya puedes mandar links.")


def main() -> None:
    app = Application.builder().token(TOKEN).concurrent_updates(True).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO | filters.VIDEO | filters.VIDEO_NOTE, handle_media))
    app.add_handler(MessageHandler(filters.Document.ALL, receive_document))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle))
    app.run_polling()


if __name__ == "__main__":
    main()
