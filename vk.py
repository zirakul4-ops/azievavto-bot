"""
Дублирование постов в группу ВКонтакте.

Работает, только если заданы секрет VK_TOKEN (ключ доступа сообщества с правом «Стена»,
для фото — ещё и «Фотографии») и VK_GROUP_ID (числовой ID группы). Иначе ничего не делает.
Ошибки ВК не мешают публикации в Telegram.

post_to_vk(text, link, photo)  — сразу опубликовать текст (полезные посты, можно с фото);
python vk.py flush      — опубликовать автомобили из очереди с фотографией во ВК.
"""

import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import requests

QUEUE = Path(__file__).with_name("vk_queue.json")


VK_CTA = "🔔 Подписывайтесь на группу, чтобы первыми видеть новые авто из Китая и Кореи!"


def to_plain(text):
    """Текст для ВК: без HTML и без призыва подписаться на Telegram-канал."""
    text = html.unescape(re.sub(r"</?b>", "", text))
    lines = [l for l in text.split("\n") if not l.startswith("🔔")]
    return "\n".join(lines).rstrip()


def _creds():
    token = os.getenv("VK_TOKEN", "").strip()
    group = re.sub(r"\D", "", os.getenv("VK_GROUP_ID", ""))
    return token, group


def _wall_post(message, attachment=None):
    token, group = _creds()
    data = {"owner_id": f"-{group}", "from_group": 1, "message": message,
            "access_token": token, "v": "5.199"}
    if attachment:
        data["attachments"] = attachment
    r = requests.post("https://api.vk.com/method/wall.post", data=data, timeout=30)
    return r.json()


def _photo_api(method, token, params):
    payload = requests.post(
        f"https://api.vk.com/method/{method}",
        data={**params, "access_token": token, "v": "5.199"}, timeout=30
    )
    payload.raise_for_status()
    result = payload.json()
    if "error" in result:
        error = result["error"]
        raise RuntimeError(f"{method}: ВК {error.get('error_code')} — {error.get('error_msg')}")
    return result["response"]


def _upload_wall_photo(token, group, path):
    """Загружает фото на стену сообщества, возвращает attachment вида photo<owner>_<id>.
    Требует у ключа сообщества право «Фотографии»."""
    upload_url = _photo_api("photos.getWallUploadServer", token, {"group_id": group})["upload_url"]
    with open(path, "rb") as f:
        response = requests.post(upload_url, files={"photo": (path.name, f, "image/jpeg")}, timeout=120)
        if not response.ok:
            raise RuntimeError(f"Сервер загрузки фото: HTTP {response.status_code}")
        up = response.json()
    if not up.get("photo") or up["photo"] == "[]":
        raise RuntimeError("Сервер ВК не принял фото")
    saved = _photo_api("photos.saveWallPhoto", token, {
        "group_id": group, "photo": up["photo"], "server": up["server"], "hash": up["hash"],
    })
    if not saved:
        raise RuntimeError("ВК не сохранил фото")
    ph = saved[0]
    return f"photo{ph['owner_id']}_{ph['id']}"


def post_to_vk(text, link=None, photo=None):
    token, group = _creds()
    if not token or not group:
        return
    message = to_plain(text)
    if link:
        message += f"\n\n👉 Фото и подробности в Telegram: {link}"
    message += f"\n\n{VK_CTA}"
    attachment = None
    if photo and Path(photo).exists():
        try:
            attachment = _upload_wall_photo(os.getenv("VK_PHOTO_TOKEN", "").strip() or token, group, Path(photo))
        except Exception as e:
            print(f"  ВК: фото не загрузилось ({e}), публикую без него")
    try:
        j = _wall_post(message, attachment)
        if "error" in j and attachment:
            print(f"  ВК: пост с фото не принят ({j['error'].get('error_msg')}), публикую без фото")
            j = _wall_post(message)
        if "error" in j:
            print(f"  ВК: ошибка {j['error'].get('error_code')}: {j['error'].get('error_msg')}")
        else:
            print(f"  ВК: опубликовано{' с фото' if attachment else ''}, пост {j['response'].get('post_id')}")
    except Exception as e:  # ВК не должен ломать публикацию в Telegram
        print(f"  ВК: не удалось отправить ({e})")


def cover_for_page(page):
    path = urlsplit(page or "").path
    match = re.search(r"/cars/([a-zA-Z0-9_-]+)\.html$", path)
    if not match:
        raise ValueError("Не удалось определить обложку автомобиля")
    cover = QUEUE.parent / "docs" / "cars" / (match[1] + ".jpg")
    if not cover.is_file():
        raise FileNotFoundError(f"Нет обложки автомобиля: {cover.name}")
    return cover


def flush():
    if not QUEUE.exists():
        print("Очередь ВК пуста")
        return True
    q = json.loads(QUEUE.read_text(encoding="utf-8"))
    token, group = _creds()
    if not q:
        return True
    if not token or not group:
        print("ВК не настроен — посты оставлены в очереди")
        return False
    photo_token = os.getenv("VK_PHOTO_TOKEN", "").strip()
    if not photo_token and any(not item.get("vk_photo") for item in q):
        print("ВК: отсутствует пользовательский VK_PHOTO_TOKEN — посты оставлены в очереди")
        return False
    left = []
    for item in q:
        page, tg = item.get("page"), item.get("tg")
        message = to_plain(item["text"])
        if tg:
            message += f"\n\n👉 Все фото и подробности: {tg}"
        message += f"\n\n{VK_CTA}"
        try:
            attachment = item.get("vk_photo")
            if not attachment:
                attachment = _upload_wall_photo(photo_token, group, cover_for_page(page))
                item["vk_photo"] = attachment
            j = _wall_post(message, attachment)
            if "error" in j:
                print(f"  ВК: ошибка {j['error'].get('error_code')}: {j['error'].get('error_msg')}")
                left.append(item)
            else:
                print(f"  ВК: опубликовано с фото, пост {j['response'].get('post_id')}")
        except Exception as e:
            details = type(e).__name__ if isinstance(e, requests.RequestException) else str(e)
            print(f"  ВК: пост оставлен в очереди ({details})")
            left.append(item)
    QUEUE.write_text(json.dumps(left, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return not left


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "flush":
    sys.exit(0 if flush() else 1)
