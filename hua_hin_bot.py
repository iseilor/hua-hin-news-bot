import feedparser
from deep_translator import GoogleTranslator
import telebot
import time
import schedule
import os
import requests
from datetime import datetime, timedelta
import re
import html
import json

# Настройки. Секреты и идентификатор канала задаются только через окружение.
BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN', '').strip()
GROUP_CHAT_ID = os.getenv('TELEGRAM_CHAT_ID', '').strip()
RSS_FEEDS = [
    
    'https://www.matichon.co.th/feed',
    'https://www.thairath.co.th/rss/news',
    'https://www.nationthailand.com/rss',
    'https://www.huahintoday.com/feed/',
    'https://thethaiger.com/tag/hua-hin/feed',
    'https://www.bangkokpost.com/rss/data/thailand.xml'
]
KEYWORDS = ['หัวหิน', 'ประจวบคีรีขันธ์', 'Hua Hin', 'HuaHin', 'Prachuap Khiri Khan']
SENT_FILE = 'sent_news.txt'
DEEPSEEK_API_KEY = os.getenv('DEEPSEEK_API_KEY', '').strip()
DEEPSEEK_ENDPOINT = 'https://api.deepseek.com/v1/chat/completions'

bot = None

# Загрузка отправленных новостей
if os.path.exists(SENT_FILE):
    with open(SENT_FILE, 'r', encoding='utf-8') as f:
        sent_links = set(line.strip() for line in f)
else:
    sent_links = set()

def strip_html(text):
    """Удаляет HTML-теги и преобразует HTML-сущности"""
    # Удаление HTML-тегов
    clean = re.sub(r'<[^<]+?>', '', text)
    # Преобразование HTML-сущностей
    clean = html.unescape(clean)
    return clean.strip()

def improve_with_deepseek(text):
    """Улучшает текст с помощью DeepSeek API без служебных пометок"""
    if not text.strip() or not DEEPSEEK_API_KEY:
        return text
        
    headers = {
        'Authorization': f'Bearer {DEEPSEEK_API_KEY}',
        'Content-Type': 'application/json'
    }
    
    payload = {
        "model": "deepseek-chat",
        "messages": [
            {
                "role": "system",
                "content": "Ты профессиональный редактор новостей. Перепиши текст на русском языке, сделав его более профессиональным, сохраняя точный смысл оригинального текста. Устрани ошибки перевода и неясные места. Не добавляй лишней информации, комментариев и пометок о редактировании. Просто верни улучшенный текст без каких-либо пояснений."
            },
            {
                "role": "user",
                "content": text
            }
        ],
        "temperature": 0.7,
        "max_tokens": 2000
    }
    
    try:
        response = requests.post(
            DEEPSEEK_ENDPOINT,
            headers=headers,
            json=payload,
            timeout=30
        )
        response.raise_for_status()
        result = response.json()
        cleaned_text = result['choices'][0]['message']['content'].strip()
        
        # Удаление возможных технических пометок
        cleaned_text = re.sub(r'\([Тт]екст.*?\)', '', cleaned_text)
        cleaned_text = re.sub(r'\[.*?\]', '', cleaned_text)
        return cleaned_text.strip()
    except Exception as e:
        print(f"DeepSeek API error: {e}")
        return text

def translate_text(text, src_lang='th'):
    try:
        if src_lang == 'th':
            # Перевод с тайского через английский
            en_translator = GoogleTranslator(source='th', target='en')
            en_text = en_translator.translate(text)
            ru_translator = GoogleTranslator(source='en', target='ru')
            ru_text = ru_translator.translate(en_text)
        else:
            # Прямой перевод для английского и других языков
            ru_translator = GoogleTranslator(source='auto', target='ru')
            ru_text = ru_translator.translate(text)
        
        # Улучшение перевода через DeepSeek
        return improve_with_deepseek(ru_text)
    except Exception as e:
        print(f"Translation error: {e}")
        # Запасной вариант: перевод напрямую через DeepSeek
        return translate_with_deepseek(text)

def translate_with_deepseek(text):
    """Переводит текст на русский через DeepSeek. Возвращает None при ошибке."""
    if not text.strip():
        return text
    if not DEEPSEEK_API_KEY:
        return None

    headers = {
        'Authorization': f'Bearer {DEEPSEEK_API_KEY}',
        'Content-Type': 'application/json'
    }

    payload = {
        "model": "deepseek-chat",
        "messages": [
            {
                "role": "system",
                "content": "Ты профессиональный переводчик новостей. Переведи текст на русский язык, сохраняя точный смысл. Не добавляй комментариев и пояснений, верни только перевод."
            },
            {
                "role": "user",
                "content": text
            }
        ],
        "temperature": 0.3,
        "max_tokens": 2000
    }

    try:
        response = requests.post(
            DEEPSEEK_ENDPOINT,
            headers=headers,
            json=payload,
            timeout=30
        )
        response.raise_for_status()
        result = response.json()
        return result['choices'][0]['message']['content'].strip()
    except Exception as e:
        print(f"DeepSeek translation error: {e}")
        return None

def get_image_url(entry):
    """Извлекает URL главного изображения из записи RSS"""
    # Проверка media_content
    if 'media_content' in entry and entry.media_content:
        for media in entry.media_content:
            if 'url' in media and media['url'].endswith(('.jpg', '.png', '.jpeg')):
                return media['url']
    
    # Проверка enclosures
    if 'enclosures' in entry and entry.enclosures:
        for enc in entry.enclosures:
            if 'href' in enc and enc['href'].endswith(('.jpg', '.png', '.jpeg')):
                return enc['href']
    
    # Проверка content
    if 'content' in entry and entry.content:
        for content in entry.content:
            if 'value' in content:
                match = re.search(r'<img[^>]+src="([^">]+\.(?:jpg|png|jpeg))', content.value)
                if match:
                    return match.group(1)
    
    return None

def send_news(initial_load=False):
    """Основная функция для поиска и отправки новостей"""
    days_ago = 30 if initial_load else 1
    date_threshold = datetime.now() - timedelta(days=days_ago)
    found_news = False
    
    for feed_url in RSS_FEEDS:
        try:
            print(f"Проверка ленты: {feed_url}")
            feed = feedparser.parse(feed_url)
            if not feed.entries:
                print(f"  Пустая лента: {feed_url}")
                continue
            
            feed_found = False
            for entry in feed.entries:
                try:
                    # Определение даты публикации
                    pub_date = None
                    if hasattr(entry, 'published_parsed'):
                        pub_date = datetime(*entry.published_parsed[:6])
                    elif hasattr(entry, 'updated_parsed'):
                        pub_date = datetime(*entry.updated_parsed[:6])
                    
                    if not pub_date:
                        print(f"  Нет даты для: {entry.get('title', 'Без названия')}")
                        continue
                    
                    # Фильтр по дате
                    if pub_date < date_threshold:
                        continue

                    # Извлечение данных
                    title = strip_html(entry.get('title', 'Без названия'))
                    description = strip_html(entry.get('summary', '') or entry.get('description', ''))
                    link = entry.get('link', '')
                    
                    if not link or link in sent_links:
                        continue

                    # Определение языка
                    lang = 'th' if any('\u0e00' <= char <= '\u0e7f' for char in title + description) else 'en'

                    # Фильтр по ключевым словам
                    content = f"{title} {description}".lower()
                    if not any(re.search(rf'\b{re.escape(kw.lower())}\b', content) for kw in KEYWORDS):
                        continue

                    # Подготовка сообщения
                    translated_title = translate_text(title, lang)
                    translated_desc = translate_text(description, lang)

                    if translated_title is None or translated_desc is None:
                        print(f"  Перевод не удался, пропуск до следующей проверки: {title}")
                        continue

                    message = f"**{translated_title}**\n\n{translated_desc}\n\n[Источник]({link})"
                    image_url = get_image_url(entry)

                    # Отправка сообщения
                    try:
                        if image_url:
                            # Проверка доступности изображения
                            response = requests.head(image_url, timeout=10)
                            if response.status_code == 200:
                                bot.send_photo(
                                    GROUP_CHAT_ID, 
                                    image_url, 
                                    caption=message, 
                                    parse_mode='Markdown'
                                )
                            else:
                                bot.send_message(
                                    GROUP_CHAT_ID, 
                                    message, 
                                    parse_mode='Markdown'
                                )
                        else:
                            bot.send_message(
                                GROUP_CHAT_ID, 
                                message, 
                                parse_mode='Markdown'
                            )
                        
                        # Сохранение ссылки
                        sent_links.add(link)
                        with open(SENT_FILE, 'a', encoding='utf-8') as f:
                            f.write(link + '\n')
                        
                        print(f"  Отправлено: {title}")
                        found_news = True
                        feed_found = True
                        time.sleep(2)  # Задержка между отправками
                        
                    except Exception as e:
                        print(f"  Ошибка отправки: {e}")
                
                except Exception as e:
                    print(f"  Ошибка обработки записи: {e}")
            
            if not feed_found:
                print(f"  Релевантных новостей не найдено")
                
        except Exception as e:
            print(f"Ошибка обработки ленты {feed_url}: {e}")

    if initial_load and not found_news:
        print("Пока новых новостей о Хуа Хине за последние дни нет, но бот продолжает мониторинг.")

def main():
    global bot
    if not BOT_TOKEN:
        raise RuntimeError('Задайте TELEGRAM_BOT_TOKEN в переменных окружения')
    if not GROUP_CHAT_ID:
        raise RuntimeError('Задайте TELEGRAM_CHAT_ID в переменных окружения')

    bot = telebot.TeleBot(BOT_TOKEN)
    print("Бот запущен. Начинаю мониторинг новостей...")
    send_news(initial_load=True)

    # Проверка каждый час.
    schedule.every(1).hours.do(send_news)
    while True:
        try:
            schedule.run_pending()
            time.sleep(1)
        except Exception as e:
            print(f"Ошибка в основном цикле: {e}")
            time.sleep(60)


if __name__ == '__main__':
    main()
