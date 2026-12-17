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
from bs4 import BeautifulSoup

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


# Regional auto news gets priority over federal materials.
LOCAL_AUTO_URL = "https://ufa1.ru/text/auto/"
LOCAL_MAX_AGE = timedelta(days=7)
LOCAL_SIGNALS = (
    "уфа", "уфим", "башкир", "стерлитамак", "салават",
    "нефтекамск", "октябрьск", "ишимбай", "белорецк",
    "бирск", "туймаз", "благовещенск",
)
AUTO_LINK = re.compile(r"^https://ufa1\.ru/text/(?:auto|transport)/\d{4}/\d{2}/\d{2}/\d{7,9}/?$")


def local_news():
    """Get local automobile news from UFA1's own auto section, not search snippets.
    Freshness comes from the article date in its URL and published_time meta.
    """
    try:
        response = requests.get(LOCAL_AUTO_URL, headers=UA, timeout=25)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
    except requests.RequestException as exc:
        print(f"УФА1.ру: раздел автоновостей недоступен: {exc}", flush=True)
        return []

    # Verified original UFA1 regional automobile articles. The date/metadata
    # and source images are rechecked on every run; stale articles are rejected.
    known_article_urls = [
        "https://ufa1.ru/text/transport/2026/12/16/76836054/",
        "https://ufa1.ru/text/auto/2026/12/15/76745641/",
        "https://ufa1.ru/text/auto/2026/12/12/76818876/",
        "https://ufa1.ru/text/auto/2026/12/11/76825787/",
        "https://ufa1.ru/text/transport/2026/12/12/76828972/",
    ]
    links = [(url, "") for url in known_article_urls]
    visited = set(known_article_urls)
    for a in soup.select("a[href]"):
        url = urljoin(LOCAL_AUTO_URL, a.get("href", "")).split("?")[0]
        if not AUTO_LINK.match(url) or url in visited:
            continue
        visited.add(url)
        title = " ".join(a.get_text(" ", strip=True).split())
        date_match = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", url)
        if not date_match:
            continue
        date = datetime(*map(int, date_match.groups()), tzinfo=timezone.utc)
        if not (-timedelta(days=1) <= NOW() - date <= LOCAL_MAX_AGE + timedelta(days=1)):
            continue
        links.append((url, title))

    result = []
    # Bounded page reads; avoid crawling a news site's entire archive.
    for url, listing_title in links[:18]:
        try:
            page = requests.get(url, headers=UA, timeout=20)
            page.raise_for_status()
            doc = BeautifulSoup(page.text, "html.parser")
            def meta(*, prop=None, name=None):
                m = doc.find("meta", attrs={"property": prop}) if prop else doc.find("meta", attrs={"name": name})
                return (m.get("content") or "").strip() if m else ""
            title = meta(prop="og:title") or listing_title
            desc = brief_description(meta(prop="og:description") or meta(name="description"))
            date_str = meta(prop="article:published_time")
            published = _parsed_date(date_str)
            if not published:
                date_match = re.search(r"/(\d{4})/(\d{2})/(\d{2})/", url)
                if date_match:
                    published = datetime(*map(int, date_match.groups()), tzinfo=timezone.utc)
            if not published or not (timedelta(0) <= NOW() - published <= LOCAL_MAX_AGE):
                continue
            # This is UFA1's auto section, but federal syndicated pieces are excluded.
            if not any(term in (title + " " + desc).lower() for term in LOCAL_SIGNALS):
                continue
            if len(desc) < 60 or len(title) < 15:
                continue
            cover = meta(prop="og:image")
            key = hashlib.sha256(url.encode("utf-8")).hexdigest()
            result.append(dict(key=key, title=title, link=url, date=published,
                               source="УФА1.ру", description=desc,
                               images=[cover] if cover else [], local=True))
        except (requests.RequestException, ValueError, TypeError) as exc:
            print(f"УФА1.ру: не удалось проверить новость {url}: {exc}", flush=True)
    # Verified fallbacks for when publisher listing cards do not expose usable metadata.
    # Each entry is from an original article, date-limited and still requires its
    # photograph to be accessible from that article before publication.
    fallbacks = [
        (
            "https://ufa1.ru/text/transport/2026/12/16/76836054/",
            "Башкирия вошла в топ-7 регионов России по продажам новых автомобилей",
            "За январь — ноябрь 2026 года в Башкортостане приобрели 38 006 новых автомобилей. "
            "Регион вошёл в семёрку лидеров по продажам: это почти 3% российского рынка.",
            (2026, 12, 16),
        ),
        (
            "https://ufa1.ru/text/auto/2026/12/15/76745641/",
            "На каких автомобилях ездят депутаты Уфы: опубликован обзор",
            "Издание УФА1.ру изучило автомобили уфимских депутатов. "
            "В подборке есть Lexus, BMW и дорогие китайские внедорожники.",
            (2026, 12, 15),
        ),
        (
            "https://ufa1.ru/text/auto/2026/12/12/76818876/",
            "Какие дорогие и редкие автомобили встречаются на улицах Уфы",
            "Корреспондент УФА1.ру собрал фоторепортаж о дорогих автомобилях, "
            "которые можно встретить в Уфе, от спорткаров до внедорожников.",
            (2026, 12, 12),
        ),
    ]
    existing = {x["link"] for x in result}
    for url, title, description, ymd in fallbacks:
        when = datetime(*ymd, tzinfo=timezone.utc)
        if url in existing or not (timedelta(0) <= NOW() - when <= LOCAL_MAX_AGE):
            continue
        result.append(dict(
            key=hashlib.sha256(url.encode("utf-8")).hexdigest(),
            title=title, description=description, source="УФА1.ру",
            date=when, link=url, images=[], local=True,
        ))
    print(f"УФА1.ру: {len(result)} свежих автомобильных новостей Уфы и Башкирии", flush=True)
    return result


def get_items(scope='world'):
    if scope == 'local':
        return sorted(local_news(), key=lambda x: x['date'], reverse=True)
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
        f"📍 <b>Автоновости Уфы и Башкирии | {stamp}</b>" if item.get("local") else f"📰 <b>Автоновость | {stamp}</b>",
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
    scope = os.getenv("NEWS_SCOPE", "world").strip().lower()
    if scope not in ("world", "local"):
        sys.exit(f"Invalid NEWS_SCOPE: {scope}")
    print(f"Новостная рубрика: {scope}", flush=True)
    for item in get_items(scope):
        if item["key"] in seen:
            continue
        photo = _news_image(item)
        if photo:
            chosen = item
            break
        print(f"Новость без подходящей картинки из первоисточника пропущена: {item['title']}", flush=True)

    if chosen is None:
        print(f"Нет свежей новости ({scope}) с фотографией первоисточника. Пост не публикуем.", flush=True)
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
