import os
import json
import time
import random
from datetime import datetime, timedelta
import requests

VK_TOKEN = os.getenv("VK_TOKEN")
GOOGLE_API_KEY = os.getenv("GOOGLE_API_KEY")
MY_GROUP_ID = os.getenv("VK_GROUP_ID")
CATEGORIES_JSON = os.getenv("CATEGORIES_JSON", "{}")

if not VK_TOKEN or not GOOGLE_API_KEY or not MY_GROUP_ID:
    raise ValueError("Не заданы VK_TOKEN, GOOGLE_API_KEY или VK_GROUP_ID")

try:
    CATEGORIES = json.loads(CATEGORIES_JSON)
except json.JSONDecodeError as e:
    raise ValueError(f"Некорректный JSON в CATEGORIES_JSON: {e}") from e

if not isinstance(CATEGORIES, dict) or not CATEGORIES:
    raise ValueError("Не задан CATEGORIES_JSON с маппингом {название: folder_id}")

REPO_ROOT = os.getenv("GITHUB_WORKSPACE", os.getcwd())
DATA_DIR = os.getenv("DATA_DIR", REPO_ROOT)
os.makedirs(DATA_DIR, exist_ok=True)

MIN_PHOTOS = int(os.getenv("MIN_PHOTOS", "1"))
MAX_PHOTOS = int(os.getenv("MAX_PHOTOS", "9"))
POST_INTERVAL_HOURS = int(os.getenv("POST_INTERVAL_HOURS", "6"))
PUBLIC_LINK = os.getenv("PUBLIC_LINK", "")
PUBLIC_CAPTION = os.getenv("PUBLIC_CAPTION", "Подписаться")

# Настройки музыки (один случайный трек)
PLAYLIST_OWNER_ID = os.getenv("PLAYLIST_OWNER_ID", "-147845620")
PLAYLIST_ID = os.getenv("PLAYLIST_ID", "2735")
PLAYLIST_ACCESS_KEY = os.getenv("PLAYLIST_ACCESS_KEY", "c3c868612654f6a991")
AUDIO_ATTACHMENTS_JSON = os.getenv("AUDIO_ATTACHMENTS_JSON", "[]")

USED_PHOTOS_FILE = os.path.join(DATA_DIR, "used_photos.json")
CATEGORY_STATS_FILE = os.path.join(DATA_DIR, "category_stats.json")
SCHEDULED_POSTS_FILE = os.path.join(DATA_DIR, "scheduled_posts.json")


class ScheduledPhotoPoster:
    def __init__(self):
        self.api_url = "https://api.vk.com/method/"
        self.version = "5.131"
        self.timeout = 90
        self.used_photos = self._load_set(USED_PHOTOS_FILE)
        self.category_stats = self._load_stats()
        self.scheduled_posts = self._load_schedule()
        self.category_photos = {}

    def _load_set(self, path: str) -> set:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return set(json.load(f))
        return set()

    def _save_set(self, path: str, data: set) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(list(data), f, indent=2, ensure_ascii=False)

    def _load_stats(self) -> dict:
        default = {k: {"posts_count": 0, "last_post_time": None} for k in CATEGORIES}
        if os.path.exists(CATEGORY_STATS_FILE):
            with open(CATEGORY_STATS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for k in CATEGORIES:
                data.setdefault(k, {"posts_count": 0, "last_post_time": None})
            return data
        return default

    def _save_stats(self) -> None:
        with open(CATEGORY_STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(self.category_stats, f, indent=2, ensure_ascii=False)

    def _load_schedule(self) -> dict:
        default = {"last_post_time": None, "next_post_time": None, "posts_created": 0}
        if os.path.exists(SCHEDULED_POSTS_FILE):
            with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            for key in ("last_post_time", "next_post_time"):
                if data.get(key):
                    data[key] = datetime.fromisoformat(data[key])
            return data
        return default

    def _save_schedule(self) -> None:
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

    def get_drive_photos(self, folder_id: str) -> list:
        photos, token = [], None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and mimeType contains 'image/'",
                "fields": "files(id, name), nextPageToken",
                "key": GOOGLE_API_KEY,
                "pageSize": 1000,
            }
            if token:
                params["pageToken"] = token
            resp = requests.get("https://www.googleapis.com/drive/v3/files", params=params, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()
            for f in data.get("files", []):
                photos.append({
                    "id": f["id"],
                    "name": f["name"],
                    "url": f"https://drive.google.com/uc?export=download&id={f['id']}",
                })
            token = data.get("nextPageToken")
            if not token:
                break
        return photos

    def choose_category(self, target_count: int):
        eligible = {k: len(v) for k, v in self.category_photos.items() if len(v) >= target_count}
        if not eligible:
            eligible = {k: len(v) for k, v in self.category_photos.items() if v}
        if not eligible:
            return None
        max_photos = max(eligible.values())
        min_posts = min(self.category_stats[k]["posts_count"] for k in eligible)
        weights = []
        names = list(eligible.keys())
        for name in names:
            photo_w = 1 + (eligible[name] / max_photos) * 2
            posts = self.category_stats[name]["posts_count"]
            freq_w = 1.5 if posts <= min_posts else (0.7 if posts > min_posts + 2 else 1.0)
            weights.append(photo_w * freq_w)
        return random.choices(names, weights=weights, k=1)[0]

    def api(self, method: str, params: dict) -> dict:
        params = dict(params)
        params.update({"access_token": VK_TOKEN, "v": self.version})
        resp = requests.get(self.api_url + method, params=params, timeout=self.timeout)
        resp.raise_for_status()
        data = resp.json()
        if "error" in data:
            print(f"VK API ({method}): {data['error'].get('error_msg')}")
            return {}
        return data.get("response", {})

    def get_random_audio_attachment(self):
        """Пытается взять случайный трек из плейлиста VK, иначе из AUDIO_ATTACHMENTS_JSON."""
        if PLAYLIST_OWNER_ID and PLAYLIST_ID:
            params = {
                "owner_id": PLAYLIST_OWNER_ID,
                "album_id": PLAYLIST_ID,
                "count": 200,
            }
            if PLAYLIST_ACCESS_KEY:
                params["access_key"] = PLAYLIST_ACCESS_KEY

            res = self.api("audio.get", params)
            items = res.get("items", []) if isinstance(res, dict) else []
            if items:
                track = random.choice(items)
                owner_id = track.get("owner_id")
                track_id = track.get("id")
                if owner_id is not None and track_id is not None:
                    title = f"{track.get('artist', '')} — {track.get('title', '')}".strip(" —")
                    print(f"Выбран трек из плейлиста: {title}")
                    return f"audio{owner_id}_{track_id}"

        try:
            audio_pool = json.loads(AUDIO_ATTACHMENTS_JSON)
        except json.JSONDecodeError:
            audio_pool = []

        if isinstance(audio_pool, list) and audio_pool:
            chosen = random.choice(audio_pool)
            print(f"Выбран трек из AUDIO_ATTACHMENTS_JSON: {chosen}")
            return chosen

        print("Аудио не получено (плейлист недоступен для токена, AUDIO_ATTACHMENTS_JSON пуст)")
        return None

    def upload_photos(self, photos: list, caption: str):
        attachments, ids = [], []
        for photo in photos:
            for attempt in range(3):
                try:
                    raw = requests.get(photo["url"], timeout=self.timeout).content
                    srv = self.api("photos.getWallUploadServer", {"group_id": MY_GROUP_ID})
                    if not srv.get("upload_url"):
                        time.sleep(3)
                        continue
                    up = requests.post(srv["upload_url"], files={"photo": ("photo.jpg", raw)}, timeout=self.timeout)
                    up.raise_for_status()
                    up_json = up.json()
                    if not up_json.get("photo"):
                        time.sleep(3)
                        continue
                    saved = self.api("photos.saveWallPhoto", {
                        "group_id": MY_GROUP_ID,
                        "photo": up_json.get("photo"),
                        "server": up_json.get("server"),
                        "hash": up_json.get("hash"),
                        "caption": caption,
                    })
                    if isinstance(saved, list) and saved:
                        obj = saved[0]
                        attachments.append(f"photo{obj['owner_id']}_{obj['id']}")
                        ids.append(photo["id"])
                        break
                except Exception as e:
                    print(f"Ошибка загрузки (попытка {attempt + 1}): {e}")
                    time.sleep(3)
            time.sleep(2)
        return attachments, ids

    def run(self):
        for name, folder_id in CATEGORIES.items():
            all_photos = self.get_drive_photos(folder_id)
            self.category_photos[name] = [p for p in all_photos if p["id"] not in self.used_photos]

        photos_count = random.randint(MIN_PHOTOS, MAX_PHOTOS)
        category = self.choose_category(photos_count)
        if not category:
            print("Нет новых фото для публикации")
            return

        pool = self.category_photos[category]
        selected = (
            random.sample(pool, photos_count)
            if len(pool) >= photos_count
            else [random.choice(pool) for _ in range(photos_count)]
        )
        print(f"Выбрана категория '{category}', количество фото: {photos_count}")

        message = f"[{PUBLIC_LINK}|{PUBLIC_CAPTION}]" if PUBLIC_LINK else ""

        attachments, uploaded_ids = self.upload_photos(selected, message)
        if not attachments:
            print("Не удалось загрузить фото")
            return

        base = self.scheduled_posts.get("next_post_time") or datetime.now()
        publish_time = base + timedelta(hours=POST_INTERVAL_HOURS)

        post_params = {
            "owner_id": f"-{MY_GROUP_ID}",
            "from_group": 1,
            "message": message,
            "publish_date": int(publish_time.timestamp()),
            "primary_attachments_mode": "grid",
        }

        audio_attachment = self.get_random_audio_attachment()
        if audio_attachment:
            attachments_with_audio = list(attachments) + [audio_attachment]
            res = self.api("wall.post", {**post_params, "attachments": ",".join(attachments_with_audio)})
            if not res.get("post_id"):
                print("Не удалось прикрепить трек, создаю пост только с фото...")
                res = self.api("wall.post", {**post_params, "attachments": ",".join(attachments)})
        else:
            res = self.api("wall.post", {**post_params, "attachments": ",".join(attachments)})

        if res.get("post_id"):
            self.used_photos.update(uploaded_ids)
            self._save_set(USED_PHOTOS_FILE, self.used_photos)
            self.category_stats[category]["posts_count"] += 1
            self.category_stats[category]["last_post_time"] = datetime.now().isoformat()
            self._save_stats()
            self.scheduled_posts["last_post_time"] = datetime.now()
            self.scheduled_posts["next_post_time"] = publish_time
            self.scheduled_posts["posts_created"] = self.scheduled_posts.get("posts_created", 0) + 1
            self._save_schedule()
            print(f"Создан отложенный пост {res['post_id']} на {publish_time.isoformat()}")


if __name__ == "__main__":
    ScheduledPhotoPoster().run()
