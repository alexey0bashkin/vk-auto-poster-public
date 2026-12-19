import os
import re
import json
import random
from datetime import datetime
import requests

VK_TOKEN = os.getenv("VK_TOKEN")
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
MY_GROUP_ID = os.getenv("VK_GROUP_ID")
FOLDER_ID = os.getenv("DRIVE_CLIPS_FOLDER_ID")

if not VK_TOKEN or not GOOGLE_API_KEY or not MY_GROUP_ID or not FOLDER_ID:
    raise ValueError("Не заданы VK_TOKEN, GOOGLE_API_KEY, VK_GROUP_ID или DRIVE_CLIPS_FOLDER_ID")

REPO_ROOT = os.getenv("GITHUB_WORKSPACE", os.getcwd())
DATA_DIR = os.getenv("DATA_DIR", REPO_ROOT)
os.makedirs(DATA_DIR, exist_ok=True)

USED_CLIPS_FILE = os.path.join(DATA_DIR, "used_clips.json")
PUBLIC_LINK = os.getenv("PUBLIC_LINK", "")
PUBLIC_CAPTION = os.getenv("PUBLIC_CAPTION", "Подписаться")
NEW_FILE_NAME = os.getenv("CLIP_FILE_PREFIX", "clip")


class VKClipsPoster:
    def __init__(self):
        self.api_url = "https://api.vk.com/method/"
        self.version = "5.131"
        self.used_clips = self._load_used()

    def _load_used(self) -> set:
        if os.path.exists(USED_CLIPS_FILE):
            with open(USED_CLIPS_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        return set()

    def _save_used(self) -> None:
        with open(USED_CLIPS_FILE, "w", encoding="utf-8") as f:
            json.dump(list(self.used_clips), f, ensure_ascii=False, indent=2)

    def _api(self, method: str, params: dict) -> dict:
        params = dict(params)
        params.update({"access_token": VK_TOKEN, "v": self.version})
        resp = requests.get(self.api_url + method, params=params, timeout=30)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            print(f"VK API Error: {data['error'].get('error_msg')}")
            return {}
        return data.get("response", {})

    def get_clips_from_drive(self) -> list:
        clips, page_token = [], None
        while True:
            params = {
                "q": f"'{FOLDER_ID}' in parents and (mimeType contains 'video/' or mimeType contains 'application/octet-stream')",
                "fields": "files(id, name, mimeType, size), nextPageToken",
                "key": GOOGLE_API_KEY,
                "pageSize": 100,
            }
            if page_token:
                params["pageToken"] = page_token
            r = requests.get("https://www.googleapis.com/drive/v3/files", params=params, timeout=30)
            r.raise_for_status()
            data = r.json()
            for f in data.get("files", []):
                clips.append({
                    "id": f["id"],
                    "name": f["name"],
                    "url": f"https://drive.google.com/uc?export=download&id={f['id']}",
                })
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return clips

    def download_clip(self, clip: dict):
        session = requests.Session()
        resp = session.get(clip["url"], allow_redirects=True, timeout=60)
        if "confirm" in resp.text and "download" in resp.text:
            m = re.search(r"confirm=([^&]+)", resp.text)
            if m:
                resp = session.get(
                    f"{clip['url']}&confirm={m.group(1)}",
                    allow_redirects=True,
                    timeout=60,
                )
        if resp.status_code == 200 and "virus" not in resp.text.lower():
            return resp.content
        return None

    def upload_video_to_vk(self, video_data: bytes, original_name: str):
        ext = os.path.splitext(original_name)[1] or ".mp4"
        filename = f"{NEW_FILE_NAME}_{datetime.now().strftime('%Y%m%d_%H%M%S')}{ext}"
        srv = self._api("video.save", {"name": filename, "group_id": MY_GROUP_ID, "is_private": 0})
        upload_url = srv.get("upload_url")
        if not upload_url:
            return None
        up = requests.post(
            upload_url,
            files={"video_file": (filename, video_data, "video/mp4")},
            timeout=120,
        )
        if up.status_code != 200:
            return None
        return {
            "video_id": srv.get("video_id"),
            "owner_id": srv.get("owner_id"),
            "filename": filename,
        }

    def run(self):
        all_clips = self.get_clips_from_drive()
        new_clips = [c for c in all_clips if c["id"] not in self.used_clips]
        if not new_clips:
            print("Нет новых клипов")
            return
        clip = random.choice(new_clips)
        data = self.download_clip(clip)
        if not data:
            print("Не удалось скачать видео")
            return
        video_info = self.upload_video_to_vk(data, clip["name"])
        if not video_info:
            print("Не удалось загрузить видео в VK")
            return

        message = f"[{PUBLIC_LINK}|{PUBLIC_CAPTION}]" if PUBLIC_LINK else ""
        posted = self._api("wall.post", {
            "owner_id": f"-{MY_GROUP_ID}",
            "message": message,
            "attachments": f"video{video_info['owner_id']}_{video_info['video_id']}",
            "from_group": 1,
        })
        if posted.get("post_id"):
            self.used_clips.add(clip["id"])
            self._save_used()
            print(f"Опубликован клип: {video_info['filename']}")


if __name__ == "__main__":
    VKClipsPoster().run()
