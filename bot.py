
import os
import io
import re
import json
import time
import hashlib
import logging
from pathlib import Path
from datetime import datetime, timezone

import requests
import feedparser
import telebot
from mutagen import File as MutagenFile
from PIL import Image

# ---------------- SETTINGS ----------------

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
CHANNEL_ID = os.getenv("CHANNEL_ID", "@MusicParsiOfficial").strip()

AUTO_FEEDS = [
    x.strip()
    for x in os.getenv("AUTO_FEEDS", "").split(";")
    if x.strip()
]

MAX_DAILY = 12
MAX_FILE_SIZE = 50 * 1024 * 1024
HISTORY_FILE = Path("music_history.json")

logging.basicConfig(level=logging.INFO)

if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN is missing")

bot = telebot.TeleBot(BOT_TOKEN)

# ---------------- HISTORY ----------------

def load_history():
    if HISTORY_FILE.exists():
        try:
            return json.loads(
                HISTORY_FILE.read_text(encoding="utf-8")
            )
        except Exception:
            logging.exception("History read failed")

    return {"published": [], "dates": {}}


history = load_history()


def save_history():
    HISTORY_FILE.write_text(
        json.dumps(history, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )


def get_hash(data):
    return hashlib.sha256(data).hexdigest()


# ---------------- METADATA ----------------

def metadata(data):
    artist = ""
    title = ""
    cover = None

    try:
        audio = MutagenFile(io.BytesIO(data))

        if audio and audio.tags:
            tags = audio.tags

            for key in ("TPE1", "©ART", "artist"):
                if key in tags:
                    artist = str(tags[key][0])
                    break

            for key in ("TIT2", "©nam", "title"):
                if key in tags:
                    title = str(tags[key][0])
                    break

            for key in tags.keys():
                if str(key).startswith("APIC"):
                    cover = tags[key].data
                    break

            if not cover and "covr" in tags:
                cover = bytes(tags["covr"][0])

            if not cover and getattr(audio, "pictures", None):
                if audio.pictures:
                    cover = audio.pictures[0].data

    except Exception:
        logging.exception("Metadata extraction failed")

    return artist, title, cover


# ---------------- COVER ----------------

def prepare_cover(raw):
    if not raw:
        return None

    try:
        image = Image.open(io.BytesIO(raw)).convert("RGB")
        image.thumbnail((320, 320))

        output = io.BytesIO()
        image.save(output, format="JPEG", quality=85)
        output.seek(0)

        return output

    except Exception:
        logging.exception("Cover processing failed")
        return None


# ---------------- FEED ----------------

def get_cover_url(entry):
    image = getattr(entry, "image", None)

    if isinstance(image, dict):
        return image.get("href")

    itunes = getattr(entry, "itunes_image", None)

    if isinstance(itunes, dict):
        return itunes.get("href")

    if hasattr(itunes, "href"):
        return itunes.href

    return None


def get_audio_url(entry):
    for item in getattr(entry, "enclosures", []):
        url = item.get("href", "")
        mime = item.get("type", "")

        if url and (
            mime.startswith("audio/")
            or url.lower().split("?")[0].endswith(
                (".mp3", ".m4a", ".ogg", ".flac", ".wav")
            )
        ):
            return url

    return None


def download(url, max_size=MAX_FILE_SIZE):
    response = requests.get(
        url,
        timeout=60,
        stream=True,
        headers={"User-Agent": "MusicParsiBot/1.0"}
    )
    response.raise_for_status()

    content_type = response.headers.get("Content-Type", "")

    if "text/html" in content_type.lower():
        raise ValueError("URL returned a webpage, not a media file")

    content = bytearray()

    for chunk in response.iter_content(256 * 1024):
        if not chunk:
            continue

        content.extend(chunk)

        if len(content) > max_size:
            raise ValueError("File is too large")

    if not content:
        raise ValueError("Empty download")

    return bytes(content)


# ---------------- GENRE ----------------

def get_genre(entry):
    tags = getattr(entry, "tags", [])

    values = [
        str(tag.get("term", "")).lower()
        for tag in tags
    ]

    text = (
        str(getattr(entry, "title", "")) + " " +
        str(getattr(entry, "summary", "")) + " " +
        " ".join(values)
    ).lower()

    if any(x in text for x in ["hip-hop", "hip hop", "rap"]):
        return "English Hip-Hop"

    if "dance" in text:
        return "English Dance"

    if any(x in text for x in ["relax", "ambient", "chill"]):
        return "English Relaxing"

    if "pop" in text:
        return "English Pop"

    return "نامشخص"


# ---------------- PUBLISH ----------------

def publish(data, artist, title, genre, cover):
    digest = get_hash(data)

    if digest in history["published"]:
        logging.info("Duplicate skipped: %s", title)
        return False

    caption = (
        "🎧 موزیک پارسی 🎶\n\n"
        f"🎤 خواننده: {artist}\n"
        f"🎵 آهنگ: {title}\n"
        f"🎼 سبک: {genre}\n\n"
        "#MusicParsi #موزیک_پارسی"
    )

    audio = io.BytesIO(data)
    audio.name = "music.mp3"

    thumb = prepare_cover(cover)

    if thumb:
        bot.send_audio(
            CHANNEL_ID,
            audio,
            caption=caption,
            title=title[:64],
            performer=artist[:64],
            thumbnail=thumb
        )
    else:
        bot.send_audio(
            CHANNEL_ID,
            audio,
            caption=caption,
            title=title[:64],
            performer=artist[:64]
        )

    history["published"].append(digest)

    today = datetime.now(timezone.utc).date().isoformat()
    history["dates"][today] = history["dates"].get(today, 0) + 1

    save_history()

    logging.info("Published: %s - %s", artist, title)
    return True


# ---------------- AUTO PUBLISH ----------------

def main():
    today = datetime.now(timezone.utc).date().isoformat()
    count = history["dates"].get(today, 0)

    if count >= MAX_DAILY:
        logging.info("Daily limit reached")
        return

    if not AUTO_FEEDS:
        logging.info("No authorized feeds configured")
        return

    for feed_url in AUTO_FEEDS:
        if count >= MAX_DAILY:
            break

        try:
            feed = feedparser.parse(feed_url)

            for entry in feed.entries:
                if count >= MAX_DAILY:
                    break

                audio_url = get_audio_url(entry)

                if not audio_url:
                    continue

                try:
                    data = download(audio_url)
                    artist, title, embedded_cover = metadata(data)

                    artist = artist or getattr(
                        entry, "author", "Unknown artist"
                    )

                    title = title or getattr(
                        entry, "title", "Unknown title"
                    )

                    cover = embedded_cover

                    if not cover:
                        cover_url = get_cover_url(entry)

                        if cover_url:
                            cover = download(
                                cover_url,
                                max_size=5 * 1024 * 1024
                            )

                    genre = get_genre(entry)

                    if publish(data, artist, title, genre, cover):
                        count += 1

                except Exception:
                    logging.exception("Entry processing failed")

        except Exception:
            logging.exception("Feed processing failed")

    logging.info("Run finished. Published today: %s", count)


if __name__ == "__main__":
    main()
