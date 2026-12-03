import os
import json
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
from google import genai

# Ключи берутся из защищённых секретов GitHub
TG_BOT_TOKEN = os.environ["TG_BOT_TOKEN"]
# Поддерживаем несколько чатов/каналов через запятую
TG_CHAT_IDS = [chat.strip() for chat in os.environ["TG_CHAT_ID"].split(",") if chat.strip()]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

API_URL = "https://www.srbvoz.rs/wp-json/wp/v2/info_post?per_page=10"
SITE_URL = "https://w3.srbvoz.rs/redvoznje"
STATE_FILE = "seen_news.json"

MAX_AGE_MINUTES = 180       # Запас 180 минут на случай задержек расписания GitHub
START_HOUR = 7             # Начало отправки: 07:00
END_HOUR = 20              # Конец отправки: 20:00
REQUEST_DELAY = 5          # Пауза 5 секунд при задержке ответа сервера
MAX_RETRIES = 3
TIMEZONE = ZoneInfo("Europe/Belgrade")

client = genai.Client(api_key=GEMINI_API_KEY)


def load_seen():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return set(json.load(f))
    return set()


def save_seen(seen_set):
    recent_ids = sorted(list(seen_set))[-200:]
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(recent_ids, f, ensure_ascii=False, indent=2)


def clean_html(html_text: str) -> str:
    soup = BeautifulSoup(html_text, "html.parser")
    return soup.get_text(" ", strip=True)


def get_fresh_news():
    headers = {"User-Agent": "Mozilla/5.0"}
    posts = []

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = requests.get(API_URL, headers=headers, timeout=30)
            response.raise_for_status()
            data = response.json()

            if isinstance(data, list) and len(data) > 0:
                posts = data
                break
            else:
                print(f"Попытка {attempt}: пустой ответ, ждём {REQUEST_DELAY} сек...")
        except Exception as e:
            print(f"Попытка {attempt}: ошибка ({e}), ждём {REQUEST_DELAY} сек...")

        if attempt < MAX_RETRIES:
            time.sleep(REQUEST_DELAY)

    now = datetime.now(TIMEZONE)
    fresh_items = []

    for post in posts:
        post_id = post["id"]
        post_dt = datetime.fromisoformat(post["date"]).replace(tzinfo=TIMEZONE)
        age = now - post_dt

        if timedelta(seconds=0) <= age <= timedelta(minutes=MAX_AGE_MINUTES):
            title = clean_html(post["title"]["rendered"])
            content = clean_html(post["content"]["rendered"])
            link = post.get("link", SITE_URL)
            fresh_items.append({
                "id": post_id,
                "date": post["date"],
                "text": f"{title}. {content}",
                "link": link
            })

    return list(reversed(fresh_items))


def translate_and_shorten(serbian_text: str) -> str:
    prompt = f"""
Ты — транспортный информатор для пассажиров поездов в Сербии (Srbijavoz).
Переведи новость с сербского на русский и максимально сократи её до 1–2 коротких предложений.
Никаких приветствий и лишних слов. Обязательно сохрани: номера поездов, станции отправления и прибытия, время.

ПРАВИЛО ПЕРВОГО СЛОВА (СТРОГО):
Сообщение должно начинаться с одного из ключевых слов заглавными буквами:
- Если поезд отменён полностью или на части маршрута -> начинай строго с: ❌ ОТМЕНА:
- Если поезд задерживается / опаздывает -> начинай строго с: ⏳ ОПОЗДАНИЕ:
- Если вместо поезда пустили автобус -> начинай строго с: 🚌 ЗАМЕНА:
- Если изменился маршрут, расписание, остановки или восстановили движение -> начинай строго с: ⚠️ ИЗМЕНЕНИЕ:

Примеры идеальных ответов:
"❌ ОТМЕНА: поезд 8010 из Овчи в Батайницу (08:10)."
"⏳ ОПОЗДАНИЕ: поезд 2904 из Ниша в Земун (15:40) задерживается примерно на 60 минут."
"🚌 ЗАМЕНА: вместо поездов 2760 и 2762 из Заечара в Майданпек организован автобус."
"⚠️ ИЗМЕНЕНИЕ: движение поездов на участке Словец – Дивци восстановлено."

Текст новости:
{serbian_text}
"""
    res = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
    )
    return res.text.strip()


def send_to_telegram(text: str):
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    for chat_id in TG_CHAT_IDS:
        try:
            data = {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True
            }
            resp = requests.post(url, json=data, timeout=15)
            resp.raise_for_status()
            print(f"Успешно отправлено в {chat_id}")
        except Exception as e:
            print(f"Ошибка отправки в {chat_id}: {e}")


def main():
    now = datetime.now(TIMEZONE)
    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] Запуск проверки...")

    if not (START_HOUR <= now.hour < END_HOUR):
        print(f"Ночной режим (рабочие часы {START_HOUR}:00 - {END_HOUR}:00). Выход.")
        return

    seen = load_seen()
    news_list = get_fresh_news()
    print(f"Найдено свежих новостей за последние {MAX_AGE_MINUTES} мин: {len(news_list)}")

    for item in news_list:
        if item["id"] not in seen:
            short_text = translate_and_shorten(item["text"])
            message = (
                f"🚆 <b>Srbijavoz</b>\n"
                f"{short_text}\n\n"
                f"<a href='{item['link']}'>Подробнее</a> | <a href='{SITE_URL}'>Расписание</a>"
            )
            send_to_telegram(message)
            seen.add(item["id"])
            save_seen(seen)
            print(f"Обработано (ID {item['id']}): {short_text}")
            time.sleep(2)


if __name__ == "__main__":
    main()
