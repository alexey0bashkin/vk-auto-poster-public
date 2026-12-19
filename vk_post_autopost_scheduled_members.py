import os
import re
import sys
import json
import time
import random
from datetime import datetime, timedelta
import requests

# ========== НАСТРОЙКИ ==========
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

PUBLIC_LINK = os.getenv("PUBLIC_LINK", "")
PUBLIC_CAPTION = os.getenv("PUBLIC_CAPTION", "Подписаться")

USED_PHOTOS_FILE = os.path.join(DATA_DIR, "used_photos_members.json")
CATEGORY_STATS_FILE = os.path.join(DATA_DIR, "category_stats_members.json")
USED_QUOTES_FILE = os.path.join(DATA_DIR, "used_quotes_members.json")
SCHEDULED_POSTS_FILE = os.path.join(DATA_DIR, "scheduled_posts_members.json")

CATEGORIES = {
    os.getenv("CATEGORY_NAME", "Основная"): DRIVE_FOLDER_ID
}
# ==================================================


class GoogleDrivePhotoPoster:
    def __init__(self, token: str, group_id: str, api_key: str):
        self.token = token
        self.group_id = str(group_id)
        self.api_key = api_key
        self.api_url = "https://api.vk.com/method/"
        self.version = "5.131"

        self.REQUEST_TIMEOUT = 90
        self.UPLOAD_TIMEOUT = 90

        print(f"📁 DATA_DIR: {DATA_DIR}")
        print(f"📁 Текущая директория: {os.getcwd()}")

        self.used_photos = self._load_used()
        self.category_stats = self._load_category_stats()
        self.used_quotes = self._load_used_quotes()
        self.category_photos = {}
        self.quotes = self._load_quotes()
        self.scheduled_posts = self._load_scheduled_posts()

        self._check_files()

    def _check_files(self):
        files = [
            USED_PHOTOS_FILE,
            CATEGORY_STATS_FILE,
            USED_QUOTES_FILE,
            SCHEDULED_POSTS_FILE,
        ]
        print("\n📄 Проверка файлов:")
        for file in files:
            if os.path.exists(file):
                size = os.path.getsize(file)
                print(f"   ✅ {os.path.basename(file)} - существует ({size} байт)")
            else:
                print(f"   ❌ {os.path.basename(file)} - НЕ СУЩЕСТВУЕТ (будет создан при первом запуске)")

    def _load_scheduled_posts(self):
        if os.path.exists(SCHEDULED_POSTS_FILE):
            try:
                with open(SCHEDULED_POSTS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if data.get("last_post_time"):
                        data["last_post_time"] = datetime.fromisoformat(data["last_post_time"])
                    if data.get("next_post_time"):
                        data["next_post_time"] = datetime.fromisoformat(data["next_post_time"])
                    data.setdefault("posts_created", 0)
                    return data
            except Exception as e:
                print(f"   ⚠️ Ошибка загрузки {SCHEDULED_POSTS_FILE}: {e}")
        return {"last_post_time": None, "next_post_time": None, "posts_created": 0}

    def _save_scheduled_posts(self):
        try:
            data_to_save = {
                "last_post_time": (
                    self.scheduled_posts["last_post_time"].isoformat()
                    if self.scheduled_posts.get("last_post_time")
                    else None
                ),
                "next_post_time": (
                    self.scheduled_posts["next_post_time"].isoformat()
                    if self.scheduled_posts.get("next_post_time")
                    else None
                ),
                "posts_created": self.scheduled_posts.get("posts_created", 0),
            }
            with open(SCHEDULED_POSTS_FILE, "w", encoding="utf-8") as f:
                json.dump(data_to_save, f, indent=2, ensure_ascii=False)
            print(f"   💾 Сохранено в {SCHEDULED_POSTS_FILE}")
        except Exception as e:
            print(f"   ❌ Ошибка сохранения {SCHEDULED_POSTS_FILE}: {e}")

    def get_next_post_time(self):
        next_time = self.scheduled_posts.get("next_post_time")
        if next_time is None:
            publish_time = datetime.now() + timedelta(hours=POST_INTERVAL_HOURS)
            print(f"\n📅 Первый пост: публикация через {POST_INTERVAL_HOURS} часов")
        else:
            publish_time = next_time + timedelta(hours=POST_INTERVAL_HOURS)
            print(f"\n📅 Очередной пост: через {POST_INTERVAL_HOURS} часов после предыдущего")
        print(f"   Время публикации: {publish_time.strftime('%Y-%m-%d %H:%M:%S')}")
        return publish_time

    def update_scheduled_time(self, publish_time):
        self.scheduled_posts["last_post_time"] = datetime.now()
        self.scheduled_posts["next_post_time"] = publish_time
        self.scheduled_posts["posts_created"] = self.scheduled_posts.get("posts_created", 0) + 1
        self._save_scheduled_posts()
        print(f"\n📊 Статистика:")
        print(f"   Создано отложенных постов: {self.scheduled_posts['posts_created']}")
        print(f"   Следующий пост запланирован на: {publish_time.strftime('%Y-%m-%d %H:%M:%S')}")

    def _load_used(self):
        if os.path.exists(USED_PHOTOS_FILE):
            try:
                with open(USED_PHOTOS_FILE, "r", encoding="utf-8") as f:
                    return set(json.load(f))
            except Exception as e:
                print(f"   ⚠️ Ошибка загрузки {USED_PHOTOS_FILE}: {e}")
        return set()

    def _save_used(self):
        try:
            with open(USED_PHOTOS_FILE, "w", encoding="utf-8") as f:
                json.dump(list(self.used_photos), f, indent=2, ensure_ascii=False)
            print(f"   💾 Сохранено в {USED_PHOTOS_FILE}")
        except Exception as e:
            print(f"   ❌ Ошибка сохранения {USED_PHOTOS_FILE}: {e}")

    def _load_category_stats(self):
        default = {category: {"posts_count": 0, "last_post_time": None} for category in CATEGORIES.keys()}
        if os.path.exists(CATEGORY_STATS_FILE):
            try:
                with open(CATEGORY_STATS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    for category in CATEGORIES.keys():
                        data.setdefault(category, {"posts_count": 0, "last_post_time": None})
                    return data
            except Exception as e:
                print(f"   ⚠️ Ошибка загрузки {CATEGORY_STATS_FILE}: {e}")
        return default

    def _save_category_stats(self):
        try:
            with open(CATEGORY_STATS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.category_stats, f, indent=2, ensure_ascii=False)
            print(f"   💾 Сохранено в {CATEGORY_STATS_FILE}")
        except Exception as e:
            print(f"   ❌ Ошибка сохранения {CATEGORY_STATS_FILE}: {e}")

    def _load_used_quotes(self):
        if os.path.exists(USED_QUOTES_FILE):
            try:
                with open(USED_QUOTES_FILE, "r", encoding="utf-8") as f:
                    return set(json.load(f))
            except Exception as e:
                print(f"   ⚠️ Ошибка загрузки {USED_QUOTES_FILE}: {e}")
        return set()

    def _save_used_quotes(self):
        try:
            with open(USED_QUOTES_FILE, "w", encoding="utf-8") as f:
                json.dump(list(self.used_quotes), f, indent=2, ensure_ascii=False)
            print(f"   💾 Сохранено в {USED_QUOTES_FILE}")
        except Exception as e:
            print(f"   ❌ Ошибка сохранения {USED_QUOTES_FILE}: {e}")

    def _load_quotes(self):
        try:
            quotes_file = os.path.join(DATA_DIR, "Quotes - for posting2.txt")
            if not os.path.exists(quotes_file):
                for name in ("Quotes.txt", "quotes.txt", "цитаты.txt"):
                    test_path = os.path.join(DATA_DIR, name)
                    if os.path.exists(test_path):
                        quotes_file = test_path
                        break
                else:
                    example_quotes = ["Живи моментом", "Будь собой", "Сияй ярко"]
                    with open(quotes_file, "w", encoding="utf-8") as f:
                        for quote in example_quotes:
                            f.write(quote + "\n\n")
                    return example_quotes

            with open(quotes_file, "r", encoding="utf-8") as f:
                content = f.read()

            raw_quotes = re.split(r"\n\s*\n", content.strip())
            quotes = [b.strip() for b in raw_quotes if b.strip() and not b.strip().startswith("#")]
            print(f"📖 Загружено цитат: {len(quotes)}")
            return quotes
        except Exception as e:
            print(f"❌ Ошибка загрузки цитат: {e}")
            return []

    def get_random_quote(self):
        available_quotes = [q for q in self.quotes if q not in self.used_quotes]
        if not available_quotes:
            print("⚠️ Все цитаты использованы, сбрасываю список")
            self.used_quotes.clear()
            available_quotes = self.quotes.copy()
        if not available_quotes:
            return None
        quote = random.choice(available_quotes)
        self.used_quotes.add(quote)
        self._save_used_quotes()
        return quote

    def get_photos_from_drive_folder(self, folder_id):
        url = "https://www.googleapis.com/drive/v3/files"
        photos = []
        page_token = None
        while True:
            params = {
                "q": f"'{folder_id}' in parents and mimeType contains 'image/'",
                "fields": "files(id, name), nextPageToken",
                "key": self.api_key,
                "pageSize": 1000,
            }
            if page_token:
                params["pageToken"] = page_token
            try:
                response = requests.get(url, params=params, timeout=self.REQUEST_TIMEOUT)
                response.raise_for_status()
                data = response.json()
                for file in data.get("files", []):
                    photos.append({
                        "id": file["id"],
                        "url": f"https://drive.google.com/uc?export=download&id={file['id']}",
                        "name": file["name"],
                    })
                page_token = data.get("nextPageToken")
                if not page_token:
                    break
            except Exception as e:
                print(f"   Ошибка получения списка из папки {folder_id}: {e}")
                break
        print(f"   Всего найдено фото в папке: {len(photos)}")
        return photos

    def load_all_categories(self):
        print("\n📁 Загружаем фото из всех категорий...")
        for category_name, folder_id in CATEGORIES.items():
            print(f"   Загружаем: {category_name}...")
            all_photos = self.get_photos_from_drive_folder(folder_id)
            new_photos = [p for p in all_photos if p["id"] not in self.used_photos]
            self.category_photos[category_name] = new_photos
            print(f"      Всего: {len(all_photos)} | Новых: {len(new_photos)}")
        total_new = sum(len(photos) for photos in self.category_photos.values())
        print(f"\n📊 Итого новых фото: {total_new}")
        return total_new > 0

    def choose_category_by_weight(self):
        for category_name in self.category_photos.keys():
            if len(self.category_photos[category_name]) > 0:
                print(f"\n🎯 Выбрана категория: {category_name}")
                return category_name
        return None

    def get_photos_from_category(self, category_name, count):
        photos = self.category_photos[category_name].copy()
        if not photos:
            return []
        if len(photos) >= count:
            return random.sample(photos, count)
        result_photos = photos.copy()
        while len(result_photos) < count:
            result_photos.append(random.choice(photos))
        return result_photos

    def upload_photos_to_wall(self, photos, caption_text):
        attachments = []
        uploaded_ids = []
        failed_photos = []

        for i, photo in enumerate(photos, 1):
            if photo is None or photo.get("id") == "dummy":
                continue
            print(f"   [{i}/{len(photos)}] Загружаю: {photo['name'][:50]}...")
            success = False
            for attempt in range(3):
                try:
                    img_data = requests.get(photo["url"], timeout=self.UPLOAD_TIMEOUT).content
                    upload_server = self._api_request("photos.getWallUploadServer", {"group_id": self.group_id})
                    if not isinstance(upload_server, dict) or not upload_server.get("upload_url"):
                        time.sleep(3)
                        continue
                    upload_response = requests.post(
                        upload_server["upload_url"],
                        files={"photo": ("photo.jpg", img_data)},
                        timeout=self.UPLOAD_TIMEOUT,
                    )
                    if upload_response.status_code != 200:
                        time.sleep(3)
                        continue
                    upload_data = upload_response.json()
                    if not isinstance(upload_data, dict) or not upload_data.get("photo"):
                        time.sleep(3)
                        continue
                    save_params = {
                        "group_id": self.group_id,
                        "photo": upload_data.get("photo"),
                        "server": upload_data.get("server"),
                        "hash": upload_data.get("hash"),
                        "caption": caption_text,
                    }
                    saved = self._api_request("photos.saveWallPhoto", save_params)
                    if isinstance(saved, list) and saved:
                        photo_obj = saved[0]
                        attachments.append(f"photo{photo_obj['owner_id']}_{photo_obj['id']}")
                        uploaded_ids.append(photo["id"])
                        print(f"      ✅ Загружено ({len(attachments)}/{PHOTOS_PER_POST})")
                        success = True
                        break
                except requests.exceptions.Timeout:
                    if attempt == 2:
                        failed_photos.append(photo)
                    time.sleep(5)
                except Exception as e:
                    print(f"      Ошибка загрузки фото (попытка {attempt + 1}): {e}")
                    if attempt == 2:
                        failed_photos.append(photo)
                    time.sleep(3)
            if not success:
                print("      ❌ Фото не загружено после 3 попыток")
            time.sleep(2)

        if len(attachments) < PHOTOS_PER_POST:
            all_available_photos = [
                photo
                for category_photos in self.category_photos.values()
                for photo in category_photos
                if photo["id"] not in uploaded_ids and photo["id"] not in {p["id"] for p in failed_photos}
            ]
            needed = PHOTOS_PER_POST - len(attachments)
            for j in range(needed):
                if not all_available_photos:
                    break
                backup_photo = random.choice(all_available_photos)
                all_available_photos.remove(backup_photo)
                print(f"   [Запасное {j + 1}/{needed}] Загружаю: {backup_photo['name'][:50]}...")
                for attempt in range(3):
                    try:
                        img_data = requests.get(backup_photo["url"], timeout=self.UPLOAD_TIMEOUT).content
                        upload_server = self._api_request("photos.getWallUploadServer", {"group_id": self.group_id})
                        if not isinstance(upload_server, dict) or not upload_server.get("upload_url"):
                            time.sleep(3)
                            continue
                        upload_response = requests.post(
                            upload_server["upload_url"],
                            files={"photo": ("photo.jpg", img_data)},
                            timeout=self.UPLOAD_TIMEOUT,
                        )
                        if upload_response.status_code != 200:
                            time.sleep(3)
                            continue
                        upload_data = upload_response.json()
                        if not isinstance(upload_data, dict) or not upload_data.get("photo"):
                            time.sleep(3)
                            continue
                        saved = self._api_request("photos.saveWallPhoto", {
                            "group_id": self.group_id,
                            "photo": upload_data.get("photo"),
                            "server": upload_data.get("server"),
                            "hash": upload_data.get("hash"),
                            "caption": caption_text,
                        })
                        if isinstance(saved, list) and saved:
                            photo_obj = saved[0]
                            attachments.append(f"photo{photo_obj['owner_id']}_{photo_obj['id']}")
                            uploaded_ids.append(backup_photo["id"])
                            print(f"      ✅ Загружено запасное фото ({len(attachments)}/{PHOTOS_PER_POST})")
                            break
                    except Exception as e:
                        print(f"      ❌ Ошибка загрузки запасного фото: {e}")
                        time.sleep(2)
                time.sleep(1)

        return attachments, uploaded_ids

    def create_scheduled_post(self, attachments, publish_date, message):
        """Создает отложенный приватный пост (только для донатеров) с отображением в виде сетки"""
        publish_timestamp = int(publish_date.timestamp())

        params = {
            "owner_id": f"-{self.group_id}",
            "from_group": 1,
            "attachments": ",".join(attachments),
            "message": message,
            "publish_date": publish_timestamp,
            "primary_attachments_mode": "grid",
        }
        if DONUT_ENABLED:
            params["donut"] = 1
            params["donut_paid_duration"] = 86400 * 365

        print("\n📝 Отправляем запрос на создание отложенного поста...")
        print(f"   Время публикации (timestamp): {publish_timestamp}")
        print(f"   Количество фото: {len(attachments)}")
        print("   Формат отображения: СЕТКА")
        print(f"   Текст поста: {message[:100]}...")
        print("   🔒 ПОСТ БУДЕТ ПРИВАТНЫМ (только для донатеров)")

        result = self._api_request("wall.post", params)

        if result and isinstance(result, dict) and result.get("post_id"):
            post_id = result["post_id"]
            print("\n✅ ОТЛОЖЕННЫЙ ПРИВАТНЫЙ ПОСТ СОЗДАН!")
            print(f"   ID поста: {post_id}")
            print(f"   Будет опубликован: {publish_date.strftime('%Y-%m-%d %H:%M:%S')}")
            print(f"   Ссылка: https://vk.com/wall-{self.group_id}_{post_id}")
            print("   🔒 Пост доступен ТОЛЬКО для донатеров")
            print("   📐 Формат отображения: СЕТКА")
            return True, post_id

        print("\n❌ Ошибка создания отложенного поста")
        if result and isinstance(result, dict) and "error" in result:
            print(f"   Ошибка VK API: {result}")
        return False, None

    def _api_request(self, method, params):
        params = dict(params)
        params.update({"access_token": self.token, "v": self.version})
        try:
            response = requests.get(f"{self.api_url}{method}", params=params, timeout=self.REQUEST_TIMEOUT)
            response.raise_for_status()
            data = response.json()
            if "error" in data:
                print(f"      VK API ошибка ({method}): {data['error']['error_msg']}")
                return {"error": data["error"]}
            return data.get("response", {})
        except requests.exceptions.Timeout:
            print(f"      Таймаут VK API запроса ({method})")
            return {}
        except Exception as e:
            print(f"      Ошибка запроса к VK API ({method}): {e}")
            return {}

    def run(self):
        print("=" * 80)
        print("🚀 СОЗДАНИЕ ОТЛОЖЕННОГО ПРИВАТНОГО ПОСТА (ТОЛЬКО ДЛЯ ДОНАТЕРОВ)")
        print("=" * 80)

        publish_time = self.get_next_post_time()
        if not self.load_all_categories():
            print("❌ Нет новых фото для публикации")
            return

        chosen_category = self.choose_category_by_weight()
        if not chosen_category:
            print("❌ Нет доступных категорий")
            return

        photos = self.get_photos_from_category(chosen_category, PHOTOS_PER_POST)
        quote = self.get_random_quote()

        if quote:
            photo_caption = f"{quote}\n\n[{PUBLIC_LINK}|{PUBLIC_CAPTION}]" if PUBLIC_LINK else quote
            post_message = photo_caption
        else:
            photo_caption = f"[{PUBLIC_LINK}|{PUBLIC_CAPTION}]" if PUBLIC_LINK else ""
            post_message = photo_caption

        print(f"\n📝 Цитата поста: {quote if quote else 'Нет цитаты'}")
        print("🔒 Режим: ПРИВАТНЫЙ (только для донатеров)")
        print("📐 Формат отображения: СЕТКА")

        print("\n📤 Загружаем фото для отложенного поста...")
        attachments, uploaded_ids = self.upload_photos_to_wall(photos, photo_caption)

        if not attachments:
            print("❌ Не удалось загрузить ни одного фото")
            sys.exit(1)

        print(f"\n✅ Успешно загружено {len(attachments)} из {PHOTOS_PER_POST} фото")

        success, post_id = self.create_scheduled_post(attachments, publish_time, post_message)
        if not success:
            print("\n❌ Не удалось создать отложенный пост")
            sys.exit(1)

        for photo_id in uploaded_ids:
            if photo_id != "dummy":
                self.used_photos.add(photo_id)
        self._save_used()

        self.category_stats.setdefault(chosen_category, {"posts_count": 0, "last_post_time": None})
        self.category_stats[chosen_category]["posts_count"] += 1
        self.category_stats[chosen_category]["last_post_time"] = datetime.now().isoformat()
        self._save_category_stats()

        self.update_scheduled_time(publish_time)

        print("\n✨ Отложенный приватный пост успешно создан!")
        print(f"📊 Всего создано отложенных постов: {self.scheduled_posts.get('posts_created', 0)}")
        print(f"📸 Загружено фото: {len(attachments)}/{PHOTOS_PER_POST}")
        print("📐 Формат отображения: СЕТКА (primary_attachments_mode=grid)")
        print("\n⏰ Пост будет опубликован автоматически ВКонтакте в указанное время")
        print("🔒 ПОСТ НАВСЕГДА ПРИВАТНЫЙ (только для донатеров)")


if __name__ == "__main__":
    poster = GoogleDrivePhotoPoster(VK_TOKEN, MY_GROUP_ID, GOOGLE_API_KEY)
    poster.run()
