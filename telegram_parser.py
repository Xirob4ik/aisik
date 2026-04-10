import telebot
from telebot import types
import requests
import json
import concurrent.futures
from concurrent.futures import ThreadPoolExecutor
import time
from datetime import datetime
import threading
import os
import re
import random
from requests.exceptions import RequestException, Timeout

# =============== 1. НАСТРОЙКИ TELEGRAM ===============
TELEGRAM_TOKEN = "8284628698:AAG7JqHsz-Ix4JnhPlS6K_BRswmn3e8i7dM"

# Включение/выключение прокси для Telegram (True - включено, False - выключено)
USE_TELEGRAM_PROXY = False 
TELEGRAM_PROXY = "http://YgD9YD:e7DnFW@161.0.25.220:8000"

if USE_TELEGRAM_PROXY:
    from telebot import apihelper
    apihelper.proxy = {'https': TELEGRAM_PROXY}

bot = telebot.TeleBot(TELEGRAM_TOKEN)

# =============== 2. НАСТРОЙКИ ПОИСКА ===============
TARGET_ARTISTS = [
    "Dorian Electra", "Slayyyter", "Kim Petras", "6arelyhuman", "Odetari",
    "Bebe Rexha", "Asteria", "Frost Children", "Oklou", "FKA Twigs",
    "Addison Rae", "Nate Sib", "Charli XCX", "Melanie Martinez", "Doja Cat", 
    "Vitamin String Quartet", "Poppy", "A. G. Cook", "Cobrah", "horsegiirL", 
    "f5ve", "Ava Max", "Sonyyy"
]

# =============== 3. НАСТРОЙКИ ПАРСЕРА ===============
MAX_RETRIES = 3
BASE_TIMEOUT = 30
MAX_TIMEOUT = 60
RETRY_DELAY = 2
MAX_WORKERS = 15

COOKIES = "_hjSessionUser_1013895=eyJpZCI6IjU4MjJkNGQ1LWFjYjQtNTUwOC04MzZmLTVjMzM0NzcwYmEyOSIsImNyZWF0ZWQiOjE3Njg0OTI1NzMyMDksImV4aXN0aW5nIjp0cnVlfQ==; f_user=60996e03330000db08a9c69f; production.connect.sid=s%3A60996e03330000db08a9c69f%23268df0af-3099-4bbf-8d4a-ac1b2d9d9200%231768562386096.2dlIKz4U692C7BtN42dU%2BJc2kwInX%2BCsm3tZAV4lfE0"

# Включение/выключение прокси для самих запросов парсера
USE_PARSER_PROXY = False
if USE_PARSER_PROXY:
    PROXY_CONFIG = {
        "http": "http://YgD9YD:e7DnFW@161.0.25.220:8000",
        "https": "http://YgD9YD:e7DnFW@161.0.25.220:8000"
    }
else:
    PROXY_CONFIG = {}

headers = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36',
    'Cookie': COOKIES,
    'Accept': 'application/json',
    'Referer': 'https://console.feature.fm/',
}

# --- ГЛОБАЛЬНЫЕ ПЕРЕМЕННЫЕ СОСТОЯНИЯ ---
is_parsing = False
current_mode = "predefined" # predefined, specific, all
specific_artist_query = ""
parsing_thread = None
sent_tracks_set = set()
sent_tracks_lock = threading.Lock()
SENT_TRACKS_FILE = "sent_tracks.txt"

# --- ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ПАРСЕРА ---
def format_duration(seconds):
    if seconds is None or seconds <= 0:
        return "Неизвестно"
    minutes = int(seconds // 60)
    secs = int(seconds % 60)
    return f"{minutes}:{secs:02d}"

def escape_markdown(text):
    if not text:
        return text
    escape_chars = r'_*[]()~`>#+-=|{}.!'
    for char in escape_chars:
        text = text.replace(char, '\\' + char)
    if 'http' in text.lower():
        text = re.sub(r'_(?=[^/]*\.(?:jpg|jpeg|png|gif))', '\\_', text)
    return text

def ensure_file_exists(filename):
    try:
        if not os.path.exists(filename):
            with open(filename, 'w', encoding='utf-8') as f:
                f.write(f"=== ФАЙЛ СОЗДАН: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        return True
    except Exception as e:
        print(f"Ошибка создания файла {filename}: {str(e)}")
        return False

def load_sent_tracks():
    global sent_tracks_set
    ensure_file_exists(SENT_TRACKS_FILE)
    if os.path.exists(SENT_TRACKS_FILE):
        try:
            with open(SENT_TRACKS_FILE, "r", encoding="utf-8") as f:
                lines = f.readlines()
                for line in lines:
                    line = line.strip()
                    if line and line.startswith("ISRC: "):
                        isrc = line.replace("ISRC: ", "").strip()
                        sent_tracks_set.add(isrc)
        except Exception as e:
            print(f"Ошибка загрузки {SENT_TRACKS_FILE}: {str(e)}")

def save_sent_track(isrc):
    try:
        ensure_file_exists(SENT_TRACKS_FILE)
        with sent_tracks_lock:
            if isrc not in sent_tracks_set:
                sent_tracks_set.add(isrc)
                with open(SENT_TRACKS_FILE, "a", encoding="utf-8") as f:
                    f.write(f"ISRC: {isrc}\n")
                    f.write(f"Дата отправки: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n")
                    f.write("-" * 50 + "\n")
        return True
    except Exception as e:
        return False

def is_track_released(data_list):
    if not isinstance(data_list, list):
        return True
    has_valid_links = False
    for item in data_list:
        item_id = item.get('id', '').lower()
        web_url = item.get('webUrl', '')
        if item_id == 'tidal' and web_url and ('tidal.com/track/' in web_url or 'tidal.com/album/' in web_url):
            has_valid_links = True
        elif item_id == 'itunes' and web_url and ('geo.music.apple.com/' in web_url or 'music.apple.com/' in web_url):
            has_valid_links = True
        elif item_id == 'kkbox' and web_url and 'kkbox.com/' in web_url:
            has_valid_links = True
    return has_valid_links

def find_best_track_data(data_list):
    best_track = None
    max_info_score = 0
    for track in data_list:
        score = 0
        if track.get('title') and track['title'] != 'Unknown Title': score += 3
        if track.get('albumName') and track['albumName'] != 'Unknown Album': score += 2
        if track.get('imageUrl') and track['imageUrl'] not in [None, '', 'null']: score += 2
        if track.get('artists') and track['artists']: score += 1
        if score > max_info_score:
            max_info_score = score
            best_track = track
    if best_track is None and data_list:
        for track in data_list:
            if track.get('artists') or track.get('title'):
                return track
    return best_track if best_track else data_list[0] if data_list else None

def find_best_image_url(data_list):
    if isinstance(data_list, list):
        for item in data_list:
            img_url = item.get('imageUrl', '')
            if img_url and img_url not in [None, '', 'null'] and str(img_url).strip().startswith('http'):
                return str(img_url).strip()
    return ''

def safe_request(url, retries=MAX_RETRIES, current_retry=0):
    if current_retry >= retries:
        return None
    try:
        timeout = min(BASE_TIMEOUT + current_retry * 5, MAX_TIMEOUT)
        response = requests.get(url, headers=headers, proxies=PROXY_CONFIG, timeout=timeout)
        if response.status_code == 429:
            time.sleep(2 ** current_retry + random.uniform(0, 1))
            return safe_request(url, retries, current_retry + 1)
        return response
    except (Timeout, RequestException, Exception):
        time.sleep(RETRY_DELAY * (2 ** current_retry) + random.uniform(0, 1))
        return safe_request(url, retries, current_retry + 1)

def send_to_telegram_bot(chat_id, isrc, artist, title, album, duration, image_url=None):
    try:
        artist_safe = escape_markdown(artist)
        title_safe = escape_markdown(title)
        album_safe = escape_markdown(album)
        duration_safe = escape_markdown(format_duration(duration))
        isrc_safe = escape_markdown(isrc)
        
        message = f"🚨 *UNRELEASED ТРЕК* 🚨\n\n"
        message += f"🔑 *ISRC:* {isrc_safe}\n"
        message += f"🎤 *Артист:* {artist_safe}\n"
        message += f"🎵 *Название:* {title_safe}\n"
        message += f"📀 *Альбом:* {album_safe}\n"
        message += f"⏱️ *Длительность:* {duration_safe}\n"
        
        if image_url and image_url.strip().startswith('http'):
            clean_url = image_url.strip().replace("/320", "/1000")
            clean_url_safe = escape_markdown(clean_url)
            message += f"\n🖼️ *Обложка:* {clean_url_safe}"
        else:
            message += f"\n🖼️ *Обложка:* Отсутствует"
        
        bot.send_message(chat_id, message, parse_mode='MarkdownV2')
        return True
    except Exception as e:
        print(f"Ошибка отправки в ТГ: {e}")
        return False

def fetch_data(isrc, chat_id):
    url = f"https://console-api.feature.fm/smartlink-resolver/?q=isrc:{isrc}"
    response = safe_request(url, MAX_RETRIES)
    
    if response is None or response.status_code != 200:
        print(f"❌ {isrc} | Ошибка запроса (Status: {response.status_code if response else 'Timeout/None'})")
        return
        
    try:
        data = response.json()
    except json.JSONDecodeError:
        print(f"❌ {isrc} | Ошибка JSON")
        return

    if isinstance(data, list) and len(data) > 0:
        track = find_best_track_data(data)
        image_url = find_best_image_url(data)
        is_unreleased = not is_track_released(data)
    else:
        print(f"🔍 {isrc} | Не найдено")
        return

    if track is None or not is_unreleased:
        if track:
            print(f"✅ RELEASED | {isrc} | Трек уже выпущен")
        else:
            print(f"🔍 {isrc} | Нет данных о треке")
        return

    artists = track.get('artists', [])
    artist = 'Unknown Artist'
    if isinstance(artists, list) and artists:
        artist = artists[0]
    elif isinstance(artists, str):
        artist = artists
    elif 'artist' in track:
        artist = track['artist']
        
    title = track.get('title', 'Unknown Title')
    album = track.get('albumName', 'Unknown Album')
    duration = track.get('duration', None)

    if (title == 'Unknown Title' or album == 'Unknown Album') and isinstance(data, list):
        for item in data:
            if title == 'Unknown Title' and item.get('title') and item['title'] != 'Unknown Title':
                title = item['title']
            if album == 'Unknown Album' and item.get('albumName') and item['albumName'] != 'Unknown Album':
                album = item['albumName']
            if title != 'Unknown Title' and album != 'Unknown Album':
                break

    if artist == 'Unknown Artist' and title == 'Unknown Title':
        print(f"🔍 {isrc} | Неизвестный трек")
        return

    duration_str = format_duration(duration)
    print(f"🚨 UNRELEASED | {isrc} | {artist} - {title} ({duration_str})")

    # Логика фильтрации по режимам
    match_found = False
    if current_mode == "all":
        match_found = True
    elif current_mode == "predefined":
        for target in TARGET_ARTISTS:
            if target.lower() in artist.lower():
                match_found = True
                break
    elif current_mode == "specific":
        if specific_artist_query.lower() in artist.lower():
            match_found = True

    if match_found:
        with sent_tracks_lock:
            if isrc in sent_tracks_set:
                print(f"⏭️ {isrc} | Уже отправлялся, пропускаем")
                return
        
        print(f"🎯 ОТПРАВКА В ТГ: {isrc} | {artist} - {title}")
        if send_to_telegram_bot(chat_id, isrc, artist, title, album, duration, image_url):
            save_sent_track(isrc)

def parser_main_loop(prefix, start_num_str, chat_id):
    global is_parsing
    current_num = int(start_num_str)
    
    msg = f"▶️ Парсинг запущен!\nНачальный ISRC: {prefix}{start_num_str}\nРежим: {current_mode}"
    print(f"\n{'='*50}\n{msg}\n{'='*50}")
    bot.send_message(chat_id, msg)
    
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        futures = set()
        while is_parsing:
            while len(futures) < MAX_WORKERS and is_parsing:
                num_str = str(current_num).zfill(len(start_num_str))
                isrc = f"{prefix}{num_str}"
                
                futures.add(executor.submit(fetch_data, isrc, chat_id))
                current_num += 1
            
            if not futures:
                break
                
            done, futures = concurrent.futures.wait(futures, return_when=concurrent.futures.FIRST_COMPLETED)
            time.sleep(0.1)
            
    last_checked = f"{prefix}{str(current_num-1).zfill(len(start_num_str))}"
    msg_stop = f"⏹ Парсинг остановлен.\nПоследний проверенный номер: {last_checked}"
    print(f"\n{'='*50}\n{msg_stop}\n{'='*50}")
    bot.send_message(chat_id, msg_stop)

# --- TELEGRAM BOT HANDLERS ---

@bot.message_handler(commands=['start'])
def send_welcome(message):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True)
    btn1 = types.KeyboardButton('Режим: Заданные артисты')
    btn2 = types.KeyboardButton('Режим: Конкретный артист')
    btn3 = types.KeyboardButton('Режим: Все unreleased')
    btn4 = types.KeyboardButton('▶️ Старт')
    btn5 = types.KeyboardButton('⏹ Стоп')
    btn6 = types.KeyboardButton('🗑 Очистить историю (sent_tracks)')
    markup.add(btn1, btn2, btn3)
    markup.add(btn4, btn5)
    markup.add(btn6)
    
    bot.send_message(message.chat.id, 
                     "Привет! Я бот-парсер ISRC.\n\n"
                     "Выбери режим работы, а затем нажми '▶️ Старт'.\n"
                     f"Текущий режим: *{current_mode}*", 
                     reply_markup=markup, parse_mode="Markdown")

@bot.message_handler(func=lambda message: message.text == '🗑 Очистить историю (sent_tracks)')
def clear_history(message):
    global sent_tracks_set
    try:
        with sent_tracks_lock:
            sent_tracks_set.clear()
            with open(SENT_TRACKS_FILE, 'w', encoding='utf-8') as f:
                f.write(f"=== ФАЙЛ ОЧИЩЕН: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        bot.send_message(message.chat.id, "✅ История отправленных треков успешно очищена! Теперь бот сможет отправлять треки, которые уже находил ранее.")
        print("\n" + "="*50)
        print("🗑 История sent_tracks очищена пользователем!")
        print("="*50 + "\n")
    except Exception as e:
        bot.send_message(message.chat.id, f"❌ Ошибка при очистке истории: {str(e)}")

@bot.message_handler(func=lambda message: message.text.startswith('Режим:'))
def set_mode(message):
    global current_mode
    if 'Заданные артисты' in message.text:
        current_mode = "predefined"
        bot.send_message(message.chat.id, "✅ Режим установлен: Поиск по заданному списку артистов.")
    elif 'Все unreleased' in message.text:
        current_mode = "all"
        bot.send_message(message.chat.id, "✅ Режим установлен: Поиск ВСЕХ unreleased треков.")
    elif 'Конкретный артист' in message.text:
        current_mode = "specific"
        msg = bot.send_message(message.chat.id, "Напиши имя артиста для поиска:")
        bot.register_next_step_handler(msg, process_specific_artist)

def process_specific_artist(message):
    global specific_artist_query
    specific_artist_query = message.text.strip()
    bot.send_message(message.chat.id, f"✅ Режим установлен: Поиск артиста *{specific_artist_query}*", parse_mode="Markdown")

@bot.message_handler(func=lambda message: message.text == '▶️ Старт')
def start_command(message):
    global is_parsing
    if is_parsing:
        bot.send_message(message.chat.id, "⚠️ Парсинг уже запущен! Сначала остановите его кнопкой '⏹ Стоп'.")
        return
    
    msg = bot.send_message(message.chat.id, "Введите стартовый ISRC (например, QZZ4J2600024 или USSM12600024):")
    bot.register_next_step_handler(msg, process_start_isrc)

def process_start_isrc(message):
    global is_parsing, parsing_thread
    isrc_input = message.text.strip()
    
    # Разделяем ISRC на префикс и числовую часть
    match = re.search(r"(\d+)$", isrc_input)
    if match:
        num_part = match.group(1)
        prefix_part = isrc_input[:-len(num_part)]
    else:
        bot.send_message(message.chat.id, "❌ Неверный формат ISRC. Пожалуйста, введите ISRC, оканчивающийся на цифры (например, USSM12600024).")
        return
        
    is_parsing = True
    parsing_thread = threading.Thread(target=parser_main_loop, args=(prefix_part, num_part, message.chat.id))
    parsing_thread.start()

@bot.message_handler(func=lambda message: message.text == '⏹ Стоп')
def stop_command(message):
    global is_parsing
    if not is_parsing:
        bot.send_message(message.chat.id, "⚠️ Парсинг не запущен.")
        return
    
    is_parsing = False
    bot.send_message(message.chat.id, "⏳ Останавливаю парсинг... Дожидаюсь завершения текущих запросов.")

if __name__ == '__main__':
    load_sent_tracks()
    print("Бот запущен. Отправьте /start в Telegram.")
    bot.infinity_polling()
