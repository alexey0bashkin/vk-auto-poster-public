import os
import sys
import re
import json
import time
import random
from datetime import datetime, timedelta
import requests

VK_TOKEN = os.getenv("VK_TOKEN")
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
MY_GROUP_ID = os.getenv("VK_GROUP_ID")
DRIVE_FOLDER_ID = os.getenv("DRIVE_FOLDER_ID")

if not VK_TOKEN or not GOOGLE_API_KEY or not MY_GROUP_ID or not DRIVE_FOLDER_ID:
    raise ValueError(
        "Не заданы обязательные переменные окружения: "
        "VK_TOKEN, GOOGLE_API_KEY, VK_GROUP_ID, DRIVE_FOLDER_ID"
    )

REPO_ROOT = os.getenv("GITHUB_WORKSPACE", os.getcwd())
DATA_DIR = os.getenv("DATA_DIR", REPO_ROOT)
os.makedirs(DATA_DIR, exist_ok=True)


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


PHOTOS_PER_POST = env_int("PHOTOS_PER_POST", 9)
POST_INTERVAL_HOURS = env_int("POST_INTERVAL_HOURS", 12)
DONUT_ENABLED = os.getenv("DONUT_ENABLED", "1") == "1"
DONUT_FLAG = os.getenv("DONUT_FLAG", "0") == "1"
DONUT_PAID_DURATION = env_int("DONUT_PAID_DURATION", -1)

PUBLIC_LINK = os.getenv("PUBLIC_LINK", "")
PUBLIC_CAPTION = os.getenv("PUBLIC_CAPTION", "Подписаться")

USED_PHOTOS_FILE = os.path.join(DATA_DIR, "used_photos_members.json")
CATEGORY_STATS_FILE = os.path.join(DATA_DIR, "category_stats_members.json")
USED_QUOTES_FILE = os.path.join(DATA_DIR, "used_quotes_members.json")
SCHEDULED_POSTS_FILE = os.path.join(DATA_DIR, "scheduled_posts_members.json")

CATEGORIES = {
    os.getenv("CATEGORY_NAME", "Основная"): DRIVE_FOLDER_ID
}


class GoogleDrivePhotoPoster:
    def __init__(self, token: str, group_id: str, api_key: str):
        self.token = token
        self.group_id = str(group_id)
        self.api_key = api_key
        self.api_url = "https://api.vk.com/method/"
        self.version = "5.199"
        self.request_timeout = 90
        self.upload_timeout = 90

        self.used_photos = self._load_set(USED_PHOTOS_FILE)
        self.used_quotes = self._load_set(USED_QUOTES_FILE)
        self.category_stats = self._load_category_stats()
        self.scheduled_posts = self._load_scheduled_posts()
        self.quotes = self._load_quotes()
        self.category_photos = {}

    def _load_set(self, path: str) -> set:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return set(json.load(f))
            except Exception as e:
                print(f"Ошибка чтения {path}: {e}")
        return set()

    def _save_set(self, path: str, data: set) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(list(data), f, indent=2, ensure_ascii=False)

    def _load_category_stats(self) -> dict:
        default = {name: {"posts_count": 0, "last_post_time": None} for name in CATEGORIES}
        if not os.path.exists(CATEGORY_STATS_FILE):
            return default
        try:
            with open(CATEGORY_STATS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for name in CATEGORIES:
                data.setdefault(name, {"posts_count": 0, "last_post_time": None})
            return data
        except Exception as e:
            print(f"Ошибка чтения {CATEGORY_STATS_FILE}: {e}")
            return default

    def _save_category_stats(self) -> None:
        with open(CATEGORY_STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(self.category_stats, f, indent=2, ensure_ascii=False)

    def _load_scheduled_posts(self) -> dict:
        default = {"last_post_time": None, "next_post_time": None, "posts_created": 0}
        if not os.path.exists(SCHEDULED_POSTS_FILE):
            return default
        try:
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key in ("last_post_time", "next_post_time"):
                if data.get(key):
                    data[key] = datetime.fromisoformat(data[key])
            data.setdefault("posts_created", 0)
            return data
        except Exception as e:
            print(f"Ошибка чтения {SCHEDULED_POSTS_FILE}: {e}")
            return default

    def _save_scheduled_posts(self) -> None:
        payload = {
            "last_post_time": (
                self.scheduled_posts["last_post_time"].isoformat()
                if self.scheduled_posts["last_post_time"]
                else None
            ),
            "next_post_time": (
                self.scheduled_posts["next_post_time"].isoformat()
                if self.scheduled_posts["next_post_time"]
                else None
            ),
            "posts_created": self.scheduled_posts.get("posts_created", 0),
        }
        with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)

    def _load_quotes(self) -> list:
        for name in ("Quotes - for posting2.txt", "Quotes.txt", "quotes.txt"):
            path = os.path.join(DATA_DIR, name)
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    blocks = re.split(r"\n\s*\n", f.read().strip())
                return [b.strip() for b in blocks if b.strip() and not b.strip().startswith("#")]
        return ["Хорошего дня", "Вдохновения и сил"]

    def get_next_post_time(self) -> datetime:
        base = self.scheduled_posts.get("next_post_time") or datetime.now()
        return base + timedelta(hours=POST_INTERVAL_HOURS)

    def get_random_quote(self):
        available = [q for q in self.quotes if q not in self.used_quotes]
        if not available:
            self.used_quotes.clear()
            available = list(self.quotes)
        if not available:
            return None
        quote = random.choice(available)
        self.used_quotes.add(quote)
        self._save_set(USED_QUOTES_FILE, self.used_quotes)
        return quote

    def get_photos_from_drive_folder(self, folder_id: str) -> list:
        url = "https://www.googleapis.com/drive/v3/files"
        photos, page_token = [], None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and mimeType contains 'image/'",
                "fields": "files(id, name), nextPageToken",
                "key": self.api_key,
                "pageSize": 1000,
            }
            if page_token:
                params["pageToken"] = page_token
            resp = requests.get(url, params=params, timeout=self.request_timeout)
            resp.raise_for_status()
            data = resp.json()
            for f in data.get("files", []):
                photos.append({
                    "id": f["id"],
                    "name": f["name"],
                    "url": f"https://drive.google.com/uc?export=download&id={f['id']}",
                })
            page_token = data.get("nextPageToken")
            if not page_token:
                break
        return photos

    def load_all_categories(self) -> bool:
        total_new = 0
        for name, folder_id in CATEGORIES.items():
            all_photos = self.get_photos_from_drive_folder(folder_id)
            new_photos = [p for p in all_photos if p["id"] not in self.used_photos]
            self.category_photos[name] = new_photos
            total_new += len(new_photos)
        return total_new > 0

    def _api_request(self, method: str, params: dict) -> dict:
        params = dict(params)
        params.update({"access_token": self.token, "v": self.version})
        resp = requests.get(f"{self.api_url}{method}", params=params, timeout=self.request_timeout)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            print(f"VK API ошибка ({method}): {data['error'].get('error_msg')}")
            return {"error": data["error"]}
        return data.get("response", {})

    def upload_photos_to_wall(self, photos: list, caption_text: str):
        attachments, uploaded_ids = [], []
        for photo in photos:
            for attempt in range(3):
                try:
                    img_data = requests.get(photo["url"], timeout=self.upload_timeout).content
                    server = self._api_request("photos.getWallUploadServer", {"group_id": self.group_id})
                    upload_url = server.get("upload_url")
                    if not upload_url:
                        time.sleep(3)
                        continue
                    up_resp = requests.post(
                        upload_url,
                        files={"photo": ("photo.jpg", img_data)},
                        timeout=self.upload_timeout,
                    )
                    up_resp.raise_for_status()
                    up_data = up_resp.json()
                    if not isinstance(up_data, dict) or not up_data.get("photo"):
                        time.sleep(3)
                        continue
                    saved = self._api_request("photos.saveWallPhoto", {
                        "group_id": self.group_id,
                        "photo": up_data.get("photo"),
                        "server": up_data.get("server"),
                        "hash": up_data.get("hash"),
                        "caption": caption_text,
                    })
                    if isinstance(saved, list) and saved:
                        obj = saved[0]
                        attachments.append(f"photo{obj['owner_id']}_{obj['id']}")
                        uploaded_ids.append(photo["id"])
                        break
                except Exception as e:
                    print(f"Ошибка загрузки фото (попытка {attempt + 1}): {e}")
                    time.sleep(3)
            time.sleep(2)
        return attachments, uploaded_ids

    def create_scheduled_post(self, attachments: list, publish_date: datetime, message: str):
    params = {
        "owner_id": f"-{self.group_id}",
        "from_group": 1,
        "attachments": ",".join(attachments),
        "message": message,
        "publish_date": int(publish_date.timestamp()),
        "primary_attachments_mode": "grid",
    }
    if DONUT_ENABLED:
        if DONUT_FLAG:
            params["donut"] = 1
        if DONUT_PAID_DURATION is not None:
            params["donut_paid_duration"] = DONUT_PAID_DURATION

    result = self._api_request("wall.post", params)
    if isinstance(result, dict) and "error" in result:
        err_msg = str(result["error"].get("error_msg", "")).lower()
        if "donut" in err_msg and "donut_paid_duration" in params:
            fallback_params = dict(params)
            fallback_params.pop("donut_paid_duration", None)
            result = self._api_request("wall.post", fallback_params)

    post_id = result.get("post_id") if isinstance(result, dict) and "error" not in result else None
    return bool(post_id), post_id

    def run(self):
        publish_time = self.get_next_post_time()
        if not self.load_all_categories():
            print("Нет новых фото для публикации")
            return
        category_name = next((k for k, v in self.category_photos.items() if v), None)
        if not category_name:
            return
        pool = self.category_photos[category_name]
        selected = (
            random.sample(pool, PHOTOS_PER_POST)
            if len(pool) >= PHOTOS_PER_POST
            else [random.choice(pool) for _ in range(PHOTOS_PER_POST)]
        )

        quote = self.get_random_quote()
        link_block = f"[{PUBLIC_LINK}|{PUBLIC_CAPTION}]" if PUBLIC_LINK else ""
        message = f"{quote}\n\n{link_block}".strip() if quote else link_block

        attachments, uploaded_ids = self.upload_photos_to_wall(selected, message)
        if not attachments:
            print("Не удалось загрузить ни одного фото")
            sys.exit(1)

        ok, post_id = self.create_scheduled_post(attachments, publish_time, message)
        if not ok:
            print("Не удалось создать отложенный пост")
            sys.exit(1)

        self.used_photos.update(uploaded_ids)
        self._save_set(USED_PHOTOS_FILE, self.used_photos)
        self.category_stats[category_name]["posts_count"] += 1
        self.category_stats[category_name]["last_post_time"] = datetime.now().isoformat()
        self._save_category_stats()
        self.scheduled_posts["last_post_time"] = datetime.now()
        self.scheduled_posts["next_post_time"] = publish_time
        self.scheduled_posts["posts_created"] = self.scheduled_posts.get("posts_created", 0) + 1
        self._save_scheduled_posts()
        print(f"Создан отложенный пост {post_id} на {publish_time.isoformat()}")


if __name__ == "__main__":
    GoogleDrivePhotoPoster(VK_TOKEN, MY_GROUP_ID, GOOGLE_API_KEY).run()
