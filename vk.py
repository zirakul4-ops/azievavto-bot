"""
Дублирование постов в группу ВКонтакте.

Работает, только если заданы секрет VK_TOKEN (ключ доступа сообщества с правом «Стена»,
для фото — ещё и «Фотографии») и VK_GROUP_ID (числовой ID группы). Иначе ничего не делает.
Ошибки ВК не мешают публикации в Telegram.

post_to_vk(text, link, photo)  — сразу опубликовать текст (полезные посты, можно с фото);
python vk.py flush      — опубликовать посты из очереди vk_queue.json с карточкой-фото
                          (ссылка на страницу машины на GitHub Pages).
"""

import html
import json
import os
import re
import sys
import time
from pathlib import Path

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


def _vk_result(response, method):
    """Raise a useful error (without leaking access tokens or upload URLs)."""
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict) or "error" in payload or "response" not in payload:
        error = payload.get("error", {}) if isinstance(payload, dict) else {}
        raise RuntimeError(f"{method}: VK API error {error.get('error_code', '?')}: "
                           f"{error.get('error_msg', 'unexpected response')}")
    return payload["response"]


def _upload_wall_photo(token, group, path):
    """Upload a JPG photo to the community wall. Requires VK photo permission."""
    server = _vk_result(
        requests.get("https://api.vk.com/method/photos.getWallUploadServer",
                     params={"group_id": group, "access_token": token, "v": "5.199"},
                     timeout=30), "photos.getWallUploadServer")
    with open(path, "rb") as f:
        uploaded = requests.post(server["upload_url"], files={"photo": f}, timeout=120)
    uploaded.raise_for_status()
    up = uploaded.json()
    if not isinstance(up, dict) or not all(up.get(k) is not None for k in ("photo", "server", "hash")):
        raise RuntimeError("upload server: missing photo/server/hash")
    photos = _vk_result(
        requests.post("https://api.vk.com/method/photos.saveWallPhoto",
                      data={"group_id": group, "photo": up["photo"], "server": up["server"],
                            "hash": up["hash"], "access_token": token, "v": "5.199"},
                      timeout=30), "photos.saveWallPhoto")
    if not photos:
        raise RuntimeError("photos.saveWallPhoto: empty photo list")
    ph = photos[0]
    return f"photo{ph['owner_id']}_{ph['id']}"


def _photo_from_url(url, index):
    """Download external photos, convert to compatible JPEG and return temp path."""
    import io
    import tempfile
    from PIL import Image
    response = requests.get(url, timeout=40, headers={"User-Agent": "Mozilla/5.0"})
    response.raise_for_status()
    img = Image.open(io.BytesIO(response.content)).convert("RGB")
    img.thumbnail((2048, 2048))
    fd, path = tempfile.mkstemp(prefix=f"vk_car_{index}_", suffix=".jpg")
    try:
        with os.fdopen(fd, "wb") as f:
            img.save(f, "JPEG", quality=88)
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise
    return path


def post_to_vk(text, link=None, photo=None):
    """Post a tip to VK only when its expected photo is successfully attached."""
    token, group = _creds()
    if not token or not group:
        print("  ВК: token/group missing; tip not posted")
        return False
    message = to_plain(text)
    if link:
        message += f"\n\n👉 Фото и подробности в Telegram: {link}"
    message += f"\n\n{VK_CTA}"
    if not photo or not Path(photo).exists():
        print("  ВК: tip photo missing; refusing text-only post")
        return False
    try:
        attachment = _upload_wall_photo(token, group, photo)
        response = _wall_post(message, attachment)
        if "error" in response:
            error = response["error"]
            raise RuntimeError(f"wall.post: VK API error {error.get('error_code')}: {error.get('error_msg')}")
        print(f"  ВК: опубликовано с фото, пост {response['response'].get('post_id')}")
        return True
    except Exception as e:
        print(f"  ВК: tip not posted with photo: {e}")
        return False


def wait_for_page(url, timeout=240):
    """GitHub Pages обновляется не мгновенно — ждём, пока страница откроется."""
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            if requests.get(url, timeout=15).status_code == 200:
                return True
        except requests.RequestException:
            pass
        time.sleep(10)
    return False


def flush():
    """Post queued car listings with uploaded photos; keep failures for retry."""
    if not QUEUE.exists():
        print("Очередь ВК пуста")
        return
    q = json.loads(QUEUE.read_text(encoding="utf-8"))
    token, group = _creds()
    if not token or not group:
        print("ВК не настроен — сохраняю очередь для следующего запуска")
        return
    left = []
    for item in q:
        tg = item.get("tg")
        message = to_plain(item["text"])
        if tg:
            message += f"\n\n👉 Все фото и подробности: {tg}"
        message += f"\n\n{VK_CTA}"
        urls = item.get("photos") or []
        # Older queue entries include a saved page cover, but no source URLs.
        if not urls and item.get("page"):
            urls = [re.sub(r"\\.html$", ".jpg", item["page"])]
        attachments = []
        for i, url in enumerate(urls[:5]):
            path = None
            try:
                path = _photo_from_url(url, i)
                attachments.append(_upload_wall_photo(token, group, path))
            except Exception as e:
                print(f"  ВК: фото {i + 1} не загрузилось: {e}")
            finally:
                if path:
                    Path(path).unlink(missing_ok=True)
        if not attachments:
            print("  ВК: нет загруженных фотографий — оставляю объявление в очереди")
            left.append(item)
            continue
        try:
            response = _wall_post(message, ",".join(attachments))
            if "error" in response:
                error = response["error"]
                raise RuntimeError(f"wall.post: VK API error {error.get('error_code')}: {error.get('error_msg')}")
            print(f"  ВК: опубликовано с {len(attachments)} фото, пост {response['response'].get('post_id')}")
        except Exception as e:
            print(f"  ВК: не удалось отправить пост с фото: {e}")
            left.append(item)
    QUEUE.write_text(json.dumps(left, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__" and len(sys.argv) > 1 and sys.argv[1] == "flush":
    flush()
