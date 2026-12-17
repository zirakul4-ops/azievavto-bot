"""Проверяемый автомобильный новостной дайджест АзиевАВТО.
Публикуем одну свежую новость с коротким описанием и ссылкой на источник.
Не копируем статьи целиком и не делаем неподтверждённых выводов.
"""
import hashlib
import io
import html
import json
import os
import re
import sys
from html.parser import HTMLParser
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, urljoin

import requests
from PIL import Image, UnidentifiedImageError

STATE = Path(__file__).with_name("news_state.json")
FEEDS = [
    ("Дром", "https://www.drom.ru/export/xml/news.rss"),
    ("Мотор", "https://motor.ru/exports/rss"),
]
TOPICS = [
    "импорт", "ввоз", "пошлин", "утильсбор", "растамож", "тамож",
    "китай", "коре", "автомобил", "авторын", "кроссовер",
    "седан", "цены", "цену", "подорож", "подешев", "электромоб",
    "гибрид", "lada", "toyota", "hyundai", "kia", "volkswagen",
    "bmw", "audi", "geely", "chery", "haval", "автоваз",
    "запчаст", "дилер", "продаж", "новинк",
]
NOW = lambda: datetime.now(timezone.utc)
MAX_AGE = timedelta(hours=96)
MAX_HEADLINES = 1
UA = {"User-Agent": "AzievAvtoNewsBot/1.0 (+https://azievavto.ru)"}


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("p", "br", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1
        elif tag in ("p", "div", "li"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def brief_description(raw, limit=320):
    """Use only the original RSS excerpt. Do not generate unseen facts."""
    parser = _Text()
    parser.feed(raw or "")
    text = " ".join(html.unescape(" ".join(parser.parts)).split())
    text = re.sub(r"https?://\S+", "", text).strip()
    if not text:
        return ""
    if len(text) <= limit:
        return text
    head = text[:limit]
    # Cut at sentence boundary when possible, never splice a word.
    cuts = [m.end() for m in re.finditer(r"[.!?](?=\s|$)", head)]
    if cuts and cuts[-1] >= 100:
        return head[:cuts[-1]]
    return head.rsplit(" ", 1)[0].rstrip(" ,;:") + "…"



class _ImageMeta(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("property", "").lower() in ("og:image", "og:image:url"):
            self.urls.append(values.get("content", ""))
        if tag == "meta" and values.get("name", "").lower() == "twitter:image":
            self.urls.append(values.get("content", ""))
        if tag == "img":
            self.urls.append(values.get("src", ""))


def _rss_images(item):
    """Image URLs explicitly supplied by the news publisher in its RSS feed."""
    urls = []
    for element in item.iter():
        tag = element.tag.lower().split("}")[-1]
        if tag in ("enclosure", "content", "thumbnail"):
            url = element.get("url", "")
            typ = element.get("type", "")
            if url and (tag != "enclosure" or typ.startswith("image/")):
                urls.append(url)
    desc = item.findtext("description") or ""
    finder = _ImageMeta()
    finder.feed(desc)
    urls.extend(finder.urls)
    return urls


def _news_image(article):
    """Publisher-provided images only. Return a valid JPEG or None."""
    candidates = list(article.get("images", []))
    try:
        page = requests.get(article["link"], headers=UA, timeout=20)
        page.raise_for_status()
        parser = _ImageMeta()
        parser.feed(page.text[:500000])
        candidates.extend(parser.urls)
    except (requests.RequestException, ValueError) as error:
        print(f"Страница первоисточника недоступна для поиска фото: {error}", flush=True)

    tried = set()
    for candidate in candidates:
        url = urljoin(article["link"], html.unescape(candidate or "").strip())
        if not url.startswith("https://") or url in tried:
            continue
        tried.add(url)
        try:
            response = requests.get(url, headers=UA, timeout=20)
            response.raise_for_status()
            if len(response.content) > 9_000_000 or len(response.content) < 8000:
                continue
            with Image.open(io.BytesIO(response.content)) as original:
                original.load()
                if original.width < 600 or original.height < 300:
                    continue
                image = original.convert("RGB")
                image.thumbnail((1800, 1800))
                buf = io.BytesIO()
                image.save(buf, format="JPEG", quality=86, optimize=True)
                if buf.tell() > 9_000_000:
                    continue
                print(f"Фото новости: {url} ({original.width}x{original.height})", flush=True)
                return buf.getvalue()
        except (requests.RequestException, UnidentifiedImageError, OSError, ValueError) as error:
            print(f"Фото источника не подходит: {type(error).__name__}", flush=True)
    return None

def _parsed_date(text):
    if not text:
        return None
    try:
        dt = parsedate_to_datetime(text)
    except (ValueError, TypeError):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (ValueError, TypeError):
            return None
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def load_news():
    if not STATE.exists():
        return {"published": []}
    try:
        data = json.loads(STATE.read_text(encoding="utf-8"))
        return data if isinstance(data.get("published"), list) else {"published": []}
    except (OSError, ValueError, AttributeError):
        return {"published": []}


def get_items():
    items = []
    for source, url in FEEDS:
        try:
            response = requests.get(url, headers=UA, timeout=25)
            response.raise_for_status()
            root = ET.fromstring(response.content)
            entries = root.findall("./channel/item")
            for item in entries:
                title = " ".join((item.findtext("title") or "").split())
                link = (item.findtext("link") or "").strip()
                published = _parsed_date(item.findtext("pubDate"))
                description = brief_description(item.findtext("description") or "")
                images = _rss_images(item)
                if not title or not link or published is None or not description:
                    continue
                if not (timedelta(0) <= NOW() - published <= MAX_AGE):
                    continue
                if not any(term in title.lower() for term in TOPICS):
                    continue
                host = (urlparse(link).hostname or "").lower()
                if not host or not (host.endswith("drom.ru") or host.endswith("motor.ru")):
                    continue
                key = hashlib.sha256(link.encode("utf-8")).hexdigest()
                items.append(dict(key=key, title=title, link=link, date=published,
                                  source=source, description=description, images=images))
            print(f"{source}: {len(entries)} записей RSS", flush=True)
        except (requests.RequestException, ET.ParseError, ValueError) as e:
            print(f"Источник {source} недоступен: {type(e).__name__}: {e}", flush=True)
    return sorted(items, key=lambda x: x["date"], reverse=True)


def compose(items):
    item = items[0]
    stamp = (NOW() + timedelta(hours=5)).strftime("%d.%m.%Y")
    title = html.escape(item["title"])
    description = html.escape(item["description"])
    source = html.escape(item["source"])
    link = html.escape(item["link"], quote=True)
    return "\n".join([
        f"📰 <b>Автоновость | {stamp}</b>",
        "",
        f"🚗 <b>{title}</b>",
        "",
        description,
        "",
        f'🔗 <a href="{link}">Читать полный материал — {source}</a>',
        "",
        "🚘 <b>АзиевАВТО</b> | Подбор и импорт автомобилей в Уфу",
        "🌐 azievavto.ru | @azievavto",
    ])


def main():
    state = load_news()
    seen = set(state["published"])
    chosen = None
    photo = None
    for item in get_items():
        if item["key"] in seen:
            continue
        photo = _news_image(item)
        if photo:
            chosen = item
            break
        print(f"Новость без подходящей картинки из первоисточника пропущена: {item['title']}", flush=True)

    if chosen is None:
        print("Нет свежей новости с подходящей фотографией первоисточника. Пост не публикуем.", flush=True)
        return

    message = compose([chosen])
    print("NEWS ARTICLE: " + message, flush=True)
    if os.getenv("DRY_RUN", "").lower() in ("1", "yes", "true"):
        print("DRY_RUN: изображение проверено, публикации не было.", flush=True)
        return

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("TELEGRAM_BOT_TOKEN missing")
    chat = os.environ.get("TELEGRAM_CHANNEL", "@azievavto")
    # Telegram photo caption limit is 1024 characters after HTML entities are decoded.
    plain_caption = html.unescape(re.sub(r"<[^>]*>", "", message))
    if len(plain_caption) > 1024:
        sys.exit("News caption too long for Telegram photo; post not sent")
    result = requests.post(
        f"https://api.telegram.org/bot{token}/sendPhoto",
        data={"chat_id": chat, "caption": message, "parse_mode": "HTML"},
        files={"photo": ("news.jpg", photo, "image/jpeg")},
        timeout=90,
    )
    result.raise_for_status()
    reply = result.json()
    if not reply.get("ok"):
        sys.exit("Telegram did not accept news photo post")
    state["published"] = (state["published"] + [chosen["key"]])[-300:]
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    print("Опубликована одна новостная статья с фото первоисточника в Telegram.", flush=True)


if __name__ == "__main__":
    main()
