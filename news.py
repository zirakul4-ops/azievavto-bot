"""Проверяемый автомобильный новостной дайджест АзиевАВТО.
Публикуем только свежие заголовки с указанием источников и ссылками.
Не копируем статьи целиком и не делаем неподтверждённых выводов.
"""
import hashlib
import html
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse

import requests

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
MAX_HEADLINES = 3
UA = {"User-Agent": "AzievAvtoNewsBot/1.0 (+https://azievavto.ru)"}


def _local(node, name):
    return node.find(name)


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
                if not title or not link or published is None:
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
                                  source=source))
            print(f"{source}: {len(entries)} записей RSS", flush=True)
        except (requests.RequestException, ET.ParseError, ValueError) as e:
            print(f"Источник {source} недоступен: {type(e).__name__}: {e}", flush=True)
    return sorted(items, key=lambda x: x["date"], reverse=True)


def compose(items):
    stamp = (NOW() + timedelta(hours=5)).strftime("%d.%m.%Y")
    lines = [
        f"📰 <b>Автоновости, которые стоит знать | {stamp}</b>",
        "",
        "Выбрали свежие материалы об автомобилях и авторынке. "
        "Ссылки ведут на первоисточники, где можно проверить подробности.",
        "",
    ]
    for i, item in enumerate(items, 1):
        title = html.escape(item["title"])
        source = html.escape(item["source"])
        link = html.escape(item["link"], quote=True)
        lines.append(f'{i}️⃣ <b>{title}</b>')
        lines.append(f'Источник: <a href="{link}">{source}</a>')
        lines.append("")
    lines.extend([
        "💬 Какая из этих новостей важнее для выбора следующего автомобиля?",
        "",
        "🚘 <b>АзиевАВТО</b> | Подбор и импорт автомобилей в Уфу",
        "🌐 azievavto.ru | @azievavto",
    ])
    return "\n".join(lines)


def main():
    state = load_news()
    seen = set(state["published"])
    selected = []
    chosen_keys = set()
    for item in get_items():
        if item["key"] not in seen and item["key"] not in chosen_keys:
            selected.append(item)
            chosen_keys.add(item["key"])
        if len(selected) == MAX_HEADLINES:
            break
    if not selected:
        print("Свежих новостей нет — пост не публикуем.", flush=True)
        return
    message = compose(selected)
    print("NEWS DIGEST: " + message, flush=True)
    if os.getenv("DRY_RUN", "").lower() in ("1", "yes", "true"):
        print("DRY_RUN: публикации не было.", flush=True)
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        sys.exit("TELEGRAM_BOT_TOKEN missing")
    chat = os.environ.get("TELEGRAM_CHANNEL", "@azievavto")
    result = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data={"chat_id": chat, "text": message, "parse_mode": "HTML",
              "disable_web_page_preview": "true"},
        timeout=45,
    )
    result.raise_for_status()
    reply = result.json()
    if not reply.get("ok"):
        sys.exit("Telegram did not accept news digest")
    state["published"] = (state["published"] + [x["key"] for x in selected])[-300:]
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n",
                     encoding="utf-8")
    print("Опубликован новостной дайджест в Telegram.", flush=True)


if __name__ == "__main__":
    main()
