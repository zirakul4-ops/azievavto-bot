import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import bot
import carpage
import vk
from PIL import Image


class VKPhotos(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"VK_USER_TOKEN": "user-test", "VK_GROUP_ID": "42",
                                      "VK_TOKEN": "group-test"})
        env.start()
        self.addCleanup(env.stop)
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.queue = self.root / "vk_queue.json"
        queue_patch = patch.object(vk, "QUEUE", self.queue)
        queue_patch.start()
        self.addCleanup(queue_patch.stop)
        self.image = io.BytesIO()
        Image.new("RGB", (32, 32)).save(self.image, "WEBP")
        self.photo = self.image.getvalue()
        self.calls = []
        http = patch("vk.requests.post", side_effect=self.fake_post)
        http.start()
        self.addCleanup(http.stop)

    def fake_post(self, url, **kwargs):
        method = url.rsplit("/", 1)[1]
        data = kwargs.get("data", {})
        self.calls.append((method, data))
        if method == "upload":
            filename, content, mime = kwargs["files"]["photo"]
            self.assertEqual((filename, mime), ("photo.jpg", "image/jpeg"))
            with Image.open(io.BytesIO(content)) as image:
                self.assertEqual(image.format, "JPEG")
            payload = {"photo": "uploaded", "server": 1, "hash": "hash"}
        else:
            self.assertEqual(data["access_token"], "user-test")
            if method == "photos.getWallUploadServer":
                payload = {"response": {"upload_url": "https://example.invalid/upload"}}
            elif method == "photos.saveWallPhoto":
                count = sum(name == method for name, _ in self.calls)
                payload = {"response": [{"owner_id": -42, "id": count, "access_key": "key"}]}
            elif method == "wall.post":
                self.assertEqual(data["owner_id"], "-42")
                self.assertEqual(data["from_group"], 1)
                payload = {"response": {"post_id": 7}}
            else:
                self.fail(f"Unexpected method {method}")
        return Mock(json=Mock(return_value=payload))

    def test_car_has_five_photo_attachments(self):
        urls = [f"https://example.invalid/{index}" for index in range(5)]
        with patch.object(carpage, "QUEUE", self.queue), patch.object(carpage, "make_page"):
            carpage.make_page.return_value = "https://example.invalid/cars/123.html"
            carpage.queue_for_vk({"photos": urls}, "Автомобиль", None)
        with patch.object(bot, "download_photo", return_value=(self.photo, "image/webp")) as download:
            vk.flush()
        self.assertEqual([args[0] for args, _ in download.call_args_list], urls)
        self.assertEqual(self.calls[-1][1]["attachments"],
                         ",".join(f"photo-42_{index}_key" for index in range(1, 6)))
        self.assertEqual(json.loads(self.queue.read_text()), [])

    def test_tip_has_photo_attachment(self):
        image = self.root / "tip.webp"
        image.write_bytes(self.photo)
        vk.post_to_vk("Совет", photo=image)
        self.assertEqual(self.calls[-1][1]["attachments"], "photo-42_1_key")

    def test_legacy_queue_reads_gallery(self):
        page = self.root / "docs/cars/123.html"
        page.parent.mkdir(parents=True)
        page.write_text('<main><img src="https://example.invalid/car"></main>')
        self.queue.write_text(json.dumps([{"text": "Автомобиль", "page": "/cars/123.html"}]))
        with patch.object(bot, "download_photo", return_value=(self.photo, "image/webp")) as download:
            vk.flush()
        download.assert_called_once_with("https://example.invalid/car")
        self.assertEqual(self.calls[-1][1]["attachments"], "photo-42_1_key")

    def test_failed_upload_keeps_car_and_skips_text_only_post(self):
        item = {"text": "Автомобиль", "photos": ["https://example.invalid/car"]}
        self.queue.write_text(json.dumps([item]))
        error = Mock(json=Mock(return_value={"error": {"error_code": 27, "error_msg": "group auth"}}))
        with patch.object(bot, "download_photo", return_value=(self.photo, "image/webp")), \
                patch.object(vk.requests, "post", return_value=error) as request:
            vk.flush()
        self.assertEqual(json.loads(self.queue.read_text()), [item])
        request.assert_called_once()
        self.assertTrue(request.call_args.args[0].endswith("/photos.getWallUploadServer"))

    def test_missing_user_token_keeps_queue_without_api_calls(self):
        original = json.dumps([{"text": "Автомобиль", "photos": ["photo"]}])
        self.queue.write_text(original)
        with patch.dict(os.environ, {"VK_USER_TOKEN": ""}):
            with self.assertRaisesRegex(RuntimeError, "VK_USER_TOKEN"):
                vk.flush()
        self.assertEqual(self.queue.read_text(), original)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
