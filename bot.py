
import os
import re
import json
import time
import hashlib
import logging
import threading
import tempfile
from pathlib import Path
from datetime import datetime, timezone

import requests
import feedparser
import telebot
from mutagen import File as MutagenFile

# ---------------- CONFIG ----------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@MusicParsiOfficial").strip()

# آیدی عددی تلگرام صاحب ربات؛ بعداً تنظیم می‌کنیم
ADMIN_IDS = {
    int(x) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

# آدرس فیدهای RSS مجاز را بعداً اینجا از طریق Secret وارد می‌کنیم
AUTO_FEEDS = [
    x.strip() for x in os.getenv("AUTO_FEEDS", "").split(";")
    if x.strip()
]

PUBLISH_INTERVAL = 2 * 60 * 60
MAX_AUTO_PER_DAY = 12

DATA_FILE = Path("music_history.json")

GENRES = [
    "پاپ ایرانی",
    "رپ و هیپ‌هاپ ایرانی",
    "سنتی",
    "قدیمی و نوستالژی",
    "لری",
    "کردی",
    "بختیاری",
    "مازندرانی",
    "بندری و جنوبی",
    "شاد و عروسی",
    "غمگین",
    "عاشقانه",
    "مهمانی و رقص",
    "آرام و ریلکسی",
    "ترند ایرانی",
    "ریمیکس قدیمی",
    "ریمیکس شاد",
    "English Hip-Hop",
    "English Pop",
    "English Relaxing",
    "English Dance",
]

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing")

bot = telebot.TeleBot(BOT_TOKEN)
logging.basicConfig(level=logging.INFO)

lock = threading.Lock()


# ---------------- HISTORY ----------------

def load_history():
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    return {
        "published": [],
        "auto_times": [],
        "last_auto": 0
    }


history = load_history()


def save_history():
    with lock:
        DATA_FILE.write_text(
            json.dumps(history, ensure_ascii=False, indent=2),
            encoding="utf-8"
        )


def file_hash(path):
    digest = hashlib.sha256()

    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def already_published(digest):
    return digest in history["published"]


# ---------------- USER ACCESS ----------------

def is_admin(message):
    return message.from_user.id in ADMIN_IDS


@bot.message_handler(commands=["id"])
def show_id(message):
    bot.reply_to(
        message,
        f"شناسه عددی تلگرام شما:\n{message.from_user.id}"
    )


@bot.message_handler(commands=["start", "help"])
def start(message):
    if not is_admin(message):
        bot.reply_to(message, "این ربات خصوصی است.")
        return

    bot.reply_to(
        message,
        "🎵 ربات موزیک پارسی فعال است.\n\n"
        "برای انتشار آهنگ، فایل صوتی را همراه کپشن بفرست.\n\n"
        "قالب کپشن:\n"
        "نام خواننده\n"
        "نام آهنگ\n"
        "سبک موسیقی"
    )


# ---------------- MUSIC METADATA ----------------

def get_metadata(path):
    artist = ""
    title = ""
    cover = None

    try:
        audio = MutagenFile(path)

        if not audio:
            return artist, title, cover

        tags = audio.tags

        if not tags:
            return artist, title, cover

        for key in ["TPE1", "©ART", "artist"]:
            if key in tags:
                artist = str(tags[key][0])
                break

        for key in ["TIT2", "©nam", "title"]:
            if key in tags:
                title = str(tags[key][0])
                break

        # MP3 artwork
        for key in tags.keys():
            if key.startswith("APIC"):
                cover = tags[key].data
                break

        # MP4 artwork
        if not cover and "covr" in tags:
            cover = bytes(tags["covr"][0])

        # FLAC artwork
        if not cover and hasattr(audio, "pictures"):
            if audio.pictures:
                cover = audio.pictures[0].data

    except Exception:
        logging.exception("Metadata reading failed")

    return artist, title, cover


def parse_caption(caption):
    lines = (caption or "").splitlines()

    artist = lines[0].strip() if len(lines) > 0 else ""
    title = lines[1].strip() if len(lines) > 1 else ""
    genre = lines[2].strip() if len(lines) > 2 else "نامشخص"

    return artist, title, genre


def make_caption(artist, title, genre):
    safe = lambda x: re.sub(r"[<>]", "", str(x))

    return (
        "🎧 موزیک پارسی 🎶\n\n"
        f"🎤 خواننده: {safe(artist)}\n"
        f"🎵 آهنگ: {safe(title)}\n"
        f"🎼 سبک: {safe(genre)}\n\n"
        "#MusicParsi #موزیک_پارسی"
    )


# ---------------- PUBLISH ----------------

def publish_file(path, artist, title, genre, cover=None):
    digest = file_hash(path)

    if already_published(digest):
        return False, "این آهنگ قبلاً منتشر شده است."

    caption = make_caption(artist, title, genre)

    thumb_path = None

    try:
        if cover:
            thumb_path = Path(tempfile.mktemp(suffix=".jpg"))
            thumb_path.write_bytes(cover)

        with open(path, "rb") as music:
            if thumb_path and thumb_path.exists():
                with open(thumb_path, "rb") as thumb:
                    bot.send_audio(
                        CHANNEL_ID,
                        music,
                        caption=caption,
                        title=title[:64],
                        performer=artist[:64],
                        thumbnail=thumb
                    )
            else:
                bot.send_audio(
                    CHANNEL_ID,
                    music,
                    caption=caption,
                    title=title[:64],
                    performer=artist[:64]
                )

        history["published"].append(digest)
        save_history()

        return True, "آهنگ با موفقیت منتشر شد."

    finally:
        if thumb_path and thumb_path.exists():
            thumb_path.unlink()


# ---------------- MANUAL MUSIC ----------------

@bot.message_handler(content_types=["audio", "document"])
def receive_music(message):
    if not is_admin(message):
        bot.reply_to(message, "شما اجازه ارسال آهنگ ندارید.")
        return

    audio = message.audio or message.document

    if not audio:
        return

    try:
        file_info = bot.get_file(audio.file_id)
        content = bot.download_file(file_info.file_path)

        suffix = Path(file_info.file_path).suffix or ".mp3"

        with tempfile.NamedTemporaryFile(
            suffix=suffix,
            delete=False
        ) as temp:
            temp.write(content)
            path = temp.name

        try:
            meta_artist, meta_title, cover = get_metadata(path)

            cap_artist, cap_title, genre = parse_caption(
                message.caption
            )

            artist = cap_artist or meta_artist or "نامشخص"
            title = cap_title or meta_title or "بدون عنوان"

            success, result = publish_file(
                path,
                artist,
                title,
                genre,
                cover
            )

            bot.reply_to(
                message,
                "✅ " + result if success else "⚠️ " + result
            )

        finally:
            os.unlink(path)

    except Exception:
        logging.exception("Manual publishing failed")
        bot.reply_to(message, "❌ خطا در دریافت یا انتشار آهنگ.")


# ---------------- AUTO MUSIC SOURCES ----------------

def get_feed_cover(entry):
    image = getattr(entry, "image", None)

    if image and getattr(image, "href", None):
        return image.href

    itunes_image = getattr(entry, "itunes_image", None)

    if isinstance(itunes_image, dict):
        return itunes_image.get("href")

    if hasattr(itunes_image, "href"):
        return itunes_image.href

    return None


def download_cover(url):
    if not url:
        return None

    try:
        response = requests.get(url, timeout=20)
        response.raise_for_status()

        content_type = response.headers.get("Content-Type", "")

        if not content_type.startswith("image/"):
            return None

        if len(response.content) > 5 * 1024 * 1024:
            return None

        return response.content

    except Exception:
        logging.exception("Cover download failed")
        return None


def get_audio_url(entry):
    enclosures = getattr(entry, "enclosures", [])

    for enclosure in enclosures:
        url = enclosure.get("href", "")
        mime = enclosure.get("type", "")

        if url and (
            mime.startswith("audio/")
            or url.lower().endswith(
                (".mp3", ".m4a", ".ogg", ".flac", ".wav")
            )
        ):
            return url

    return None


def fetch_feed_items():
    items = []

    for feed_url in AUTO_FEEDS:
        try:
            feed = feedparser.parse(feed_url)

            for entry in feed.entries:
                audio_url = get_audio_url(entry)

                if not audio_url:
                    continue

                items.append({
                    "audio": audio_url,
                    "title": getattr(entry, "title", "Unknown"),
                    "artist": getattr(
                        entry, "author", "Unknown"
                    ),
                    "genre": getattr(
                        entry, "category", "Unknown"
                    ),
                    "cover": get_feed_cover(entry)
                })

        except Exception:
            logging.exception("Feed reading failed")

    return items


def auto_publish():
    if not AUTO_FEEDS:
        logging.info("No authorized RSS feeds configured.")
        return

    now = int(time.time())

    today = datetime.now(timezone.utc).date().isoformat()

    today_times = [
        t for t in history["auto_times"]
        if datetime.fromtimestamp(
            t, timezone.utc
        ).date().isoformat() == today
    ]

    if len(today_times) >= MAX_AUTO_PER_DAY:
        return

    if now - history["last_auto"] < PUBLISH_INTERVAL:
        return

    for item in fetch_feed_items():
        try:
            response = requests.get(
                item["audio"],
                timeout=60,
                stream=True
            )
            response.raise_for_status()

            total = int(response.headers.get("Content-Length", 0))

            if total > 50 * 1024 * 1024:
                continue

            with tempfile.NamedTemporaryFile(
                suffix=".mp3",
                delete=False
            ) as temp:

                size = 0

                for chunk in response.iter_content(1024 * 256):
                    if not chunk:
                        continue

                    size += len(chunk)

                    if size > 50 * 1024 * 1024:
                        break

                    temp.write(chunk)

                path = temp.name

            try:
                if size > 50 * 1024 * 1024:
                    continue

                if size == 0:
                    continue

                artist, title, embedded_cover = get_metadata(path)

                artist = artist or item["artist"]
                title = title or item["title"]
                genre = item["genre"]

                cover = (
                    embedded_cover
                    or download_cover(item["cover"])
                )

                success, result = publish_file(
                    path,
                    artist,
                    title,
                    genre,
                    cover
                )

                if success:
                    history["last_auto"] = now
                    history["auto_times"].append(now)
                    save_history()
                    logging.info(result)
                    return

            finally:
                os.unlink(path)

        except Exception:
            logging.exception("Automatic publishing failed")


# ---------------- SCHEDULER ----------------

def scheduler():
    while True:
        try:
            auto_publish()
        except Exception:
            logging.exception("Scheduler error")

        time.sleep(60)


# ---------------- START ----------------

if __name__ == "__main__":
    logging.info("Music Parsi bot started.")

    threading.Thread(
        target=scheduler,
        daemon=True
    ).start()

    bot.infinity_polling(
        skip_pending=True,
        timeout=30
    )
