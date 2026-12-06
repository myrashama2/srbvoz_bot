import os
import json
import time
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from bs4 import BeautifulSoup
from google import genai

TG_BOT_TOKEN = os.environ["TG_BOT_TOKEN"]
TG_CHAT_IDS = [chat.strip() for chat in os.environ["TG_CHAT_ID"].split(",") if chat.strip()]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

VIBER_TOKEN = os.environ.get("VIBER_TOKEN", "").strip()
VIBER_USER_ID = os.environ.get("VIBER_USER_ID", "").strip()

API_URL = "https://www.srbvoz.rs/wp-json/wp/v2/info_post?per_page=10"
SITE_URL = "https://w3.srbvoz.rs/redvoznje"
STATE_FILE = "seen_news.json"

START_HOUR = 8             # Начало отправки: 08:00
END_HOUR = 20              # Конец отправки: 19:00 (ночной режим)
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


def get_latest_news():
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

    items = []
    for post in posts:
        title = clean_html(post["title"]["rendered"])
        content = clean_html(post["content"]["rendered"])
        link = post.get("link", SITE_URL)
        items.append({
            "id": post["id"],
            "date": post["date"],
            "text": f"{title}. {content}",
            "link": link
        })

    # Возвращаем от старых к новым
    return list(reversed(items))


def format_post_date(iso_date: str) -> str:
    try:
        return datetime.fromisoformat(iso_date).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return datetime.now(TIMEZONE).strftime("%d.%m.%Y")


def translate_and_shorten(serbian_text: str, fallback_date: str = "") -> dict:
    date_hint = fallback_date or datetime.now(TIMEZONE).strftime("%d.%m.%Y")
    prompt = f"""Summarize this Srbijavoz train alert into concise Russian ("ru") and Serbian Latin ("sr") texts. Strip boilerplate ("Srbijavoz obaveštava...", "Zahvaljujemo se..."). No HTML tags.

STRICT 3-BLOCK STRUCTURE FOR BOTH LANGUAGES:
1) Line 1: ONLY status tag + event date in DD.MM.YYYY (or DD.MM.YYYY–DD.MM.YYYY; fallback: {date_hint}). NO colon, NO extra text on Line 1:
   - Cancelled (full/partial): "❌ ОТМЕНА (DD.MM.YYYY)" / "❌ OTKAZANO (DD.MM.YYYY)"
   - Delayed: "⏳ ОПОЗДАНИЕ (DD.MM.YYYY)" / "⏳ KAŠNJENJE (DD.MM.YYYY)"
   - Bus replacement: "🚌 ЗАМЕНА (DD.MM.YYYY)" / "🚌 ZAMENA AUTOBUSOM (DD.MM.YYYY)"
   - Other changes/restored traffic: "⚠️ ИЗМЕНЕНИЕ (DD.MM.YYYY)" / "⚠️ IZMENA (DD.MM.YYYY)"
2) Train list: List EVERY mentioned train on its own line starting with "- " as: `- № <number> (<time>) <Origin> — <Destination>` (add brief route/delay note in brackets if applicable). Omit this block if no train numbers exist.
3) Final line (AFTER train list): 1 short sentence summarizing the reason, BG:VOZ system, affected section, or change.

Example output JSON:
{{"ru": "❌ ОТМЕНА (06.12.2026)\\n- № 8323 (14:20) Ресник — Овча\\n- № 8320 (14:20) Овча — Ресник\\nПо техническим причинам отменены поезда системы BG:VOZ", "sr": "❌ OTKAZANO (06.12.2026)\\n- № 8323 (14:20) Resnik — Ovča\\n- № 8320 (14:20) Ovča — Resnik\\nIz tehničkih razloga otkazani su vozovi iz sistema BG:VOZ"}}

News:
{serbian_text}"""

    res = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config={"response_mime_type": "application/json"},
    )
    return json.loads(res.text.strip())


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
            print(f"Telegram: отправлено в {chat_id}")
        except Exception as e:
            print(f"Telegram ошибка ({chat_id}): {e}")


def send_to_viber(text: str):
    if not VIBER_TOKEN or not VIBER_USER_ID:
        print("Viber: не заданы VIBER_TOKEN или VIBER_USER_ID, пропуск.")
        return

    url = "https://chatapi.viber.com/pa/post"
    headers = {"X-Viber-Auth-Token": VIBER_TOKEN}
    payload = {
        "from": VIBER_USER_ID,
        "type": "text",
        "text": text
    }
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=15)
        res_json = resp.json()
        if res_json.get("status") == 0:
            print("Viber: пост успешно опубликован в канал")
        else:
            print(f"Viber ошибка API: {res_json}")
    except Exception as e:
        print(f"Viber ошибка запроса: {e}")


def main():
    now = datetime.now(TIMEZONE)
    print(f"[{now.strftime('%Y-%m-%d %H:%M:%S')}] Запуск проверки...")

    if not (START_HOUR <= now.hour < END_HOUR):
        print(f"Ночной режим (рабочие часы {START_HOUR}:00 - {END_HOUR}:00). Выход.")
        return

    seen = load_seen()
    news_list = get_latest_news()
    new_items = [item for item in news_list if item["id"] not in seen]
    print(f"Всего получено: {len(news_list)}, из них новых: {len(new_items)}")

    for item in new_items:
        post_date = format_post_date(item.get("date", ""))
        summaries = translate_and_shorten(item["text"], fallback_date=post_date)
        ru_text = summaries.get("ru", "")
        sr_text = summaries.get("sr", "")

        tg_message = (
            f"{ru_text}\n\n"
            f"<a href='{item['link']}'>Подробнее</a> | <a href='{SITE_URL}'>Расписание</a>"
        )
        send_to_telegram(tg_message)

        viber_message = (
            f"{sr_text}\n\n"
            f"Detaljnije: {item['link']}\n"
            f"Red vožnje: {SITE_URL}"
        )
        send_to_viber(viber_message)

        seen.add(item["id"])
        save_seen(seen)
        print(f"Обработано (ID {item['id']})")
        time.sleep(2)


if __name__ == "__main__":
    main()