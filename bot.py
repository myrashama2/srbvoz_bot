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

API_URL = "https://www.srbvoz.rs/wp-json/wp/v2/info_post?per_page=10"
SITE_URL = "https://w3.srbvoz.rs/redvoznje"
STATE_FILE = "seen_news.json"

START_HOUR = 6            # Начало отправки: 07:00
END_HOUR = 24              # Конец отправки: 20:00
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
    # Преобразуем дату публикации из ISO-формата в ДД.ММ.ГГГГ
    try:
        return datetime.fromisoformat(iso_date).strftime("%d.%m.%Y")
    except (TypeError, ValueError):
        return datetime.now(TIMEZONE).strftime("%d.%m.%Y")


def translate_and_shorten(serbian_text: str, fallback_date: str = "") -> str:
    date_hint = fallback_date or datetime.now(TIMEZONE).strftime("%d.%m.%Y")
    prompt = f"""
Ты — транспортный информатор для пассажиров поездов в Сербии (Srbijavoz).
Переведи новость с сербского на русский и убери канцелярит («Srbijavoz obaveštava...», «Zahvaljujemo se...»).
Никаких приветствий и лишних слов.

СТРОГАЯ СТРУКТУРА СООБЩЕНИЯ (3 БЛОКА ПО ПОРЯДКУ):
1) Первая строка — ТОЛЬКО событие и дата в скобках в формате (ДД.ММ.ГГГГ), без двоеточия и без какого-либо текста после скобки.
2) Далее — список ВСЕХ поездов из новости (каждый с новой строки через «- »).
3) В самом конце, ПОСЛЕ списка поездов — краткое описание новости в 1 предложение (причина, система BG:VOZ, участок отмены/замены или суть изменения).

Запрещено писать описание новости, причину отмены или вводные фразы в первой строке или перед списком поездов!

ВАРИАНТЫ ПЕРВОЙ СТРОКИ (СТРОГО ОДИН):
- Если поезда отменены полностью или на части маршрута -> ❌ ОТМЕНА (ДД.ММ.ГГГГ)
- Если поезда задерживаются / опаздывают -> ⏳ ОПОЗДАНИЕ (ДД.ММ.ГГГГ)
- Если вместо поездов пустили автобус -> 🚌 ЗАМЕНА (ДД.ММ.ГГГГ)
- Если изменился маршрут, расписание, остановки или восстановили движение -> ⚠️ ИЗМЕНЕНИЕ (ДД.ММ.ГГГГ)

ПРАВИЛА ДЛЯ ДАТЫ:
- Возьми дату события из текста новости и приведи к виду (ДД.ММ.ГГГГ), например (06.12.2026).
- Если указан диапазон дат, напиши через тире, например (06.12.2026–08.12.2026).
- Если дата в тексте не указана явно (например, написано «сегодня»), используй ({date_hint}).

ГЛАВНОЕ ПРАВИЛО ПОЛНОТЫ (КРИТИЧНО):
- Перечисли ВСЕ без исключения поезда, упомянутые в новости! Нельзя пропускать ни один номер поезда, направление или время отправления.
- Для каждого поезда укажи: номер, время отправления в скобках, станции отправления и прибытия (если у разных поездов отличаются детали, например участок или время задержки, добавь их кратко в скобках).
- Если в новости нет конкретных номеров поездов, пропусти список и выведи краткое описание сразу со второй строки.

Примеры идеальных ответов:

Пример 1 (отмена BG:VOZ):
❌ ОТМЕНА (06.12.2026)
- № 8323 (14:20) Ресник — Овча
- № 8320 (14:20) Овча — Ресник
По техническим причинам не пойдут поезда системы BG:VOZ

Пример 2 (отмена одного поезда):
❌ ОТМЕНА (06.12.2026)
- № 8010 (08:10) Овча — Батайница
Поезд отменён по техническим причинам

Пример 3 (опоздание):
⏳ ОПОЗДАНИЕ (06.12.2026)
- № 540 (09:00) Белград Центр — Нови-Сад
Ожидается задержка около 25 минут из-за технических неполадок

Пример 4 (замена на автобус):
🚌 ЗАМЕНА (06.12.2026)
- № 2760, 2762 (06:20, 14:40) Заечар — Майданпек
- № 2761, 2763 (09:25, 17:40) Майданпек — Заечар
Из-за проблем на путях вместо поездов организован автобус на всём маршруте

Пример 5 (изменение маршрута / расписания):
⚠️ ИЗМЕНЕНИЕ (06.12.2026)
- № 8025 (14:00) Батайница — Овча
Из-за работ на инфраструктуре поезд следует только до станции Белград Центр

Пример 6 (общая новость без номеров поездов):
⚠️ ИЗМЕНЕНИЕ (06.12.2026)
Восстановлено регулярное движение поездов на участке Белград Центр — Нови-Сад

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
            print(f"Отправлено в {chat_id}")
        except Exception as e:
            print(f"Ошибка отправки в {chat_id}: {e}")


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
        short_text = translate_and_shorten(item["text"], fallback_date=post_date)
        message = (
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
