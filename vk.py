"""Публикация автомобилей из очереди и полезных постов на стене ВКонтакте."""

import html
import io
import json
import os
import re
import sys
from pathlib import Path

import requests
from PIL import Image, ImageOps

QUEUE = Path(__file__).with_name("vk_queue.json")


VK_CTA = "🔔 Подписывайтесь на группу, чтобы первыми видеть новые авто из Китая и Кореи!"


def to_plain(text):
    """Текст для ВК: без HTML и без призыва подписаться на Telegram-канал."""
    text = html.unescape(re.sub(r"</?b>", "", text))
    lines = [l for l in text.split("\n") if not l.startswith("🔔")]
    return "\n".join(lines).rstrip()



def _api(method, token, **params):
    try:
        result = requests.post(f"https://api.vk.com/method/{method}",
                               data={**params, "access_token": token, "v": "5.199"},
                               timeout=30)
        result.raise_for_status()
        payload = result.json()
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"{method}: {type(exc).__name__}") from None
    if "error" in payload:
        error = payload["error"]
        raise RuntimeError(f"{method}: VK error {error.get('error_code')}: {error.get('error_msg')}")
    return payload["response"]


def _wall_post(token, group, message, attachments=()):
    params = {"owner_id": f"-{group}", "from_group": 1, "message": message}
    if attachments:
        params["attachments"] = ",".join(attachments)
    return _api("wall.post", token, **params)["post_id"]


def _upload_wall_photo(token, group, content):
    # Источник автомобиля может вернуть WebP. Отправляем VK обычный JPEG.
    with Image.open(io.BytesIO(content)) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
    jpeg = io.BytesIO()
    image.save(jpeg, "JPEG", quality=90)

    upload = _api("photos.getWallUploadServer", token, group_id=group)
    try:
        result = requests.post(upload["upload_url"],
                               files={"photo": ("photo.jpg", jpeg.getvalue(), "image/jpeg")},
                               timeout=120)
        result.raise_for_status()
        uploaded = result.json()
    except (requests.RequestException, ValueError) as exc:
        raise RuntimeError(f"Загрузка фото ВК: {type(exc).__name__}") from None
    saved = _api("photos.saveWallPhoto", token, group_id=group, photo=uploaded["photo"],
                 server=uploaded["server"], hash=uploaded["hash"])[0]
    attachment = f"photo{saved['owner_id']}_{saved['id']}"
    if saved.get("access_key"):
        attachment += f"_{saved['access_key']}"
    return attachment


def _photo_token():
    token = os.getenv("VK_USER_TOKEN", "").strip()
    if not token:
        raise RuntimeError("для поста с фото требуется секрет VK_USER_TOKEN")
    return token


def post_to_vk(text, link=None, photo=None):
    group = re.sub(r"\D", "", os.getenv("VK_GROUP_ID", ""))
    if not group:
        return
    message = to_plain(text)
    if link:
        message += f"\n\n👉 Фото и подробности в Telegram: {link}"
    message += f"\n\n{VK_CTA}"
    try:
        if photo is None:
            token = os.getenv("VK_TOKEN", "").strip()
            if token:
                post_id = _wall_post(token, group, message)
                print(f"  ВК: опубликовано без фото, пост {post_id}")
            return
        token = _photo_token()
        attachment = _upload_wall_photo(token, group, Path(photo).read_bytes())
        post_id = _wall_post(token, group, message, [attachment])
        print(f"  ВК: опубликовано с фото, пост {post_id}")
    except Exception as exc:  # ВК не должен ломать публикацию в Telegram
        print(f"  ВК: полезный пост не отправлен ({exc})")


def _car_photo_urls(item):
    if "photos" in item:
        return item["photos"][:5]

    # Старые записи очереди содержат только адрес страницы с галереей.
    from bs4 import BeautifulSoup

    match = re.search(r"/cars/([0-9]+)\.html$", item.get("page") or "")
    if not match:
        raise RuntimeError("в записи очереди нет фотографий и страницы автомобиля")
    page = QUEUE.parent / "docs" / "cars" / f"{match[1]}.html"
    soup = BeautifulSoup(page.read_text(encoding="utf-8"), "html.parser")
    return [img["src"] for img in soup.select("main img[src]", limit=5)]


def flush():
    if not QUEUE.exists():
        print("Очередь ВК пуста")
        return
    queue = json.loads(QUEUE.read_text(encoding="utf-8"))
    if not queue:
        return
    group = re.sub(r"\D", "", os.getenv("VK_GROUP_ID", ""))
    if not group:
        print("ВК: не задан VK_GROUP_ID, очередь сохранена")
        return
    token = _photo_token()
    from bot import download_photo

    pending = []
    for item in queue:
        message = to_plain(item["text"])
        if item.get("tg"):
            message += f"\n\n👉 Все фото и подробности: {item['tg']}"
        message += f"\n\n{VK_CTA}"
        try:
            urls = _car_photo_urls(item)
            if not urls:
                raise RuntimeError("в записи очереди нет фотографий")
            photos = []
            for index, url in enumerate(urls, 1):
                content, _ = download_photo(url)
                if not content:
                    raise RuntimeError(f"не удалось скачать фото {index} из {len(urls)}")
                photos.append(content)
            attachments = [_upload_wall_photo(token, group, photo) for photo in photos]
            post_id = _wall_post(token, group, message, attachments)
            print(f"  ВК: опубликовано фото: {len(attachments)}, пост {post_id}")
        except Exception as exc:
            print(f"  ВК: автомобиль оставлен в очереди ({exc})")
            pending.append(item)
    QUEUE.write_text(json.dumps(pending, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "flush":
    try:
        flush()
    except RuntimeError as exc:
        sys.exit(f"ВК: {exc}")
