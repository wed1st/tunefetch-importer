#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Скрипт для бесплатного скачивания музыки и синхронизированных текстов (караоке LRC)
с последующей загрузкой в ваш Go (Gin) API.

Источники:
- Аудио: YouTube / YouTube Music (через yt-dlp в MP3, без подписок и гео-блоков)
- Тексты с посекундными таймкодами: База LRCLIB (https://lrclib.net)
- Загрузка в ваш API: POST /api/music/upload (multipart/form-data)
"""

import os
import sys
import json
import time
import requests
import re
import logging
from pathlib import Path

# Попытка импорта ffmpeg из imageio_ffmpeg
try:
    import imageio_ffmpeg
    FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG_EXE = "ffmpeg"

# Сторонние библиотеки
import yt_dlp
from mutagen.mp3 import MP3
from mutagen.id3 import ID3, APIC, TIT2, TPE1, TALB, USLT, ID3NoHeaderError

# Поддержка цветов терминала
try:
    import colorama
    from colorama import Fore, Style
    colorama.init()
except ImportError:
    class Fore:
        BLACK = '\033[30m'
        RED = '\033[31m'
        GREEN = '\033[32m'
        YELLOW = '\033[33m'
        BLUE = '\033[34m'
        MAGENTA = '\033[35m'
        CYAN = '\033[36m'
        WHITE = '\033[37m'
        RESET = '\033[39m'
    class Style:
        RESET_ALL = '\033[0m'
        BRIGHT = '\033[1m'
        DIM = '\033[2m'

BASE_DIR = Path(__file__).resolve().parent
CONFIG_FILE = BASE_DIR / "music_config.json"

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler(BASE_DIR / 'music_uploader.log', encoding='utf-8'),
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger(__name__)


def load_config():
    """Загрузка конфигурации (адрес API, папка)."""
    default_config = {
        "api_url": "http://localhost:8080",
        "output_dir": str(Path.home() / "Music" / "DownloadedTracks")
    }
    if CONFIG_FILE.exists():
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                default_config.update(data)
        except Exception:
            pass
    return default_config


def save_config(config):
    """Сохранение конфигурации."""
    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Не удалось сохранить конфиг: {e}")


def sanitize_filename(name: str) -> str:
    """Очистка имени файла от запрещённых символов."""
    if not name:
        return "Unknown"
    cleaned = re.sub(r'[\\/*?:"<>|]', '_', name).strip()
    return cleaned[:120]


def format_duration(seconds: int) -> str:
    """Форматирование секунд в формат mm:ss."""
    if not seconds or seconds <= 0:
        return "0:00"
    m = seconds // 60
    s = seconds % 60
    return f"{m}:{s:02d}"


def clean_title_and_artist(raw_title: str, uploader: str = None):
    """
    Очистка названия от мусора (Official Video, Lyrics, HD и т.д.)
    и разделение на Артиста и Название трека.
    """
    cleaned = re.sub(
        r'[\(\[](official\s*(music\s*)?(video|audio|lyric|lyrics)?|audio|video|clip|hd|4k|remastered|visualizer)[\)\]]',
        '',
        raw_title,
        flags=re.IGNORECASE
    ).strip()

    artist, title = "", ""

    if ' - ' in cleaned:
        parts = cleaned.split(' - ', 1)
        artist = parts[0].strip()
        title = parts[1].strip()
    elif ' — ' in cleaned:
        parts = cleaned.split(' — ', 1)
        artist = parts[0].strip()
        title = parts[1].strip()
    else:
        # Если разделителя нет, пробуем использовать автора канала
        artist = uploader or "Unknown Artist"
        title = cleaned

    # Убираем кавычки
    artist = artist.strip('"\' ')
    title = title.strip('"\' ')
    return artist or "Unknown Artist", title or raw_title


def fetch_lyrics_lrclib(title: str, artist: str, duration_sec: int = None):
    """
    Получение синхронизированных текстов (караоке с таймкодами) из базы LRCLIB.
    Возвращает строку с таймкодами [mm:ss.xx] Текст.
    """
    print(f"{Fore.CYAN}Поиск синхронизированного текста в LRCLIB ({artist} - {title})...{Style.RESET_ALL}")
    
    headers = {
        'User-Agent': 'MusicImporter/2.0 (https://github.com/user/music-app)'
    }

    # Варианты поисковых запросов для максимального шанса найти текст
    search_queries = [
        f"{artist} {title}",
        f"{artist.replace(',', ' ')} {title}",
        title
    ]

    for search_query in search_queries:
        try:
            r = requests.get(
                'https://lrclib.net/api/search',
                params={'q': search_query.strip()},
                headers=headers,
                timeout=10
            )
            if r.status_code == 200:
                results = r.json()
                if results and isinstance(results, list):
                    for item in results:
                        synced = item.get('syncedLyrics')
                        if synced and synced.strip():
                            print(f"{Fore.GREEN}✔ Найден синхронизированный текст (LRC) в LRCLIB!{Style.RESET_ALL}")
                            return synced.strip()
                    # Если есть обычный
                    plain = results[0].get('plainLyrics')
                    if plain and plain.strip():
                        return plain.strip()
        except Exception as e:
            logger.warning(f"Ошибка поиска в LRCLIB ({search_query}): {e}")

    # 2. Попытка точного запроса /api/get
    try:
        params = {
            'artist_name': artist,
            'track_name': title
        }
        if duration_sec:
            params['duration'] = int(duration_sec)
        
        r = requests.get('https://lrclib.net/api/get', params=params, headers=headers, timeout=10)
        if r.status_code == 200:
            data = r.json()
            synced = data.get('syncedLyrics')
            if synced and synced.strip():
                print(f"{Fore.GREEN}✔ Найден точный синхронизированный текст!{Style.RESET_ALL}")
                return synced.strip()
            plain = data.get('plainLyrics')
            if plain and plain.strip():
                return plain.strip()
    except Exception:
        pass

    print(f"{Fore.YELLOW}Текст песни не найден в открытой базе LRCLIB.{Style.RESET_ALL}")
    return ""


def embed_mp3_metadata(mp3_path: Path, cover_path: Path, title: str, artist: str, album: str, lyrics: str):
    """Запись ID3-тегов и обложки в MP3-файл."""
    try:
        try:
            audio = ID3(mp3_path)
        except ID3NoHeaderError:
            audio = ID3()

        if title:
            audio.add(TIT2(encoding=3, text=title))
        if artist:
            audio.add(TPE1(encoding=3, text=artist))
        if album:
            audio.add(TALB(encoding=3, text=album))
        if lyrics:
            audio.add(USLT(encoding=3, lang='rus', desc='Lyrics', text=lyrics))
        
        if cover_path and cover_path.exists():
            with open(cover_path, 'rb') as f:
                cover_data = f.read()
            audio.add(APIC(
                encoding=3,
                mime='image/jpeg',
                type=3,  # Front cover
                desc='Cover',
                data=cover_data
            ))
        audio.save(mp3_path)
        print(f"{Fore.GREEN}✔ ID3-теги и обложка успешно встроены в MP3.{Style.RESET_ALL}")
    except Exception as e:
        logger.warning(f"Ошибка записи тегов: {e}")


def extract_metadata_from_webpage(url_or_id: str):
    """Извлечение названия и автора из HTML страницы, даже если видео 18+."""
    try:
        video_id = url_or_id
        if 'watch?v=' in url_or_id:
            m = re.search(r'v=([a-zA-Z0-9_-]+)', url_or_id)
            if m:
                video_id = m.group(1)
        elif 'youtu.be/' in url_or_id:
            video_id = url_or_id.split('/')[-1].split('?')[0]

        target_url = f"https://www.youtube.com/watch?v={video_id}"
        headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'}
        res = requests.get(target_url, headers=headers, timeout=10)

        title_match = re.search(r'<title>([^<]+) - YouTube</title>', res.text)
        author_match = re.search(r'\"ownerChannelName\":\"([^\"]+)\"', res.text) or re.search(r'\"author\":\"([^\"]+)\"', res.text)

        title = title_match.group(1).strip() if title_match else ''
        author = author_match.group(1).replace(' - Topic', '').strip() if author_match else ''
        return author, title
    except Exception:
        return "", ""


def download_from_youtube(query: str, output_dir: Path):
    """
    Скачивание трека с YouTube (по ссылке или названию) в MP3 + обложка.
    Умно очищает ссылки от плейлистов/радио (&list=RD...) и качает строго 1 видео.
    Автоматически обходит 18+ ограничения YouTube (Sign in to confirm your age).
    """
    is_url = query.startswith("http://") or query.startswith("https://")

    # Умная очистка ссылок: удаляем параметры плейлистов, миксов и радио
    if is_url:
        from urllib.parse import urlparse, parse_qs
        if 'watch?v=' in query:
            p = urlparse(query)
            qs = parse_qs(p.query)
            if 'v' in qs:
                # Оставляем только чистый ID видео без &list=RD..., &index=..., &start_radio=...
                video_id = qs['v'][0]
                query = f"https://www.youtube.com/watch?v={video_id}"
                print(f"{Fore.GREEN}✔ Обнаружен одиночный трек (параметры микса/плейлиста удалены): {query}{Style.RESET_ALL}")
        elif 'youtu.be/' in query:
            p = urlparse(query)
            video_id = p.path.strip('/')
            query = f"https://www.youtube.com/watch?v={video_id}"
        search_target = query
    else:
        search_target = f"ytsearch1:{query} audio"

    temp_id = str(int(time.time()))
    temp_base = output_dir / f"temp_{temp_id}"

    def progress_hook(d):
        if d['status'] == 'downloading':
            p = d.get('_percent_str', '').strip()
            speed = d.get('_speed_str', '').strip()
            eta = d.get('_eta_str', '').strip()
            sys.stdout.write(f"\r{Fore.CYAN}[Скачивание]{Style.RESET_ALL} {p} ({speed}, осталось {eta})   ")
            sys.stdout.flush()
        elif d['status'] == 'finished':
            sys.stdout.write(f"\r{Fore.GREEN}[Скачивание 100%]{Style.RESET_ALL} Конвертация в MP3 320 kbps...          \n")
            sys.stdout.flush()

    ydl_opts = {
        'format': 'bestaudio/best',
        'ffmpeg_location': FFMPEG_EXE,
        'noplaylist': True,  # СТРОГО 1 ТРЕК: игнорируем любые плейлисты и радио-миксы
        'postprocessors': [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '320',
        }],
        'outtmpl': str(temp_base) + '.%(ext)s',
        'quiet': True,
        'no_warnings': True,
        'default_search': 'ytsearch',
        'progress_hooks': [progress_hook],
    }

    cookies_file = BASE_DIR / "cookies.txt"
    if cookies_file.exists():
        ydl_opts['cookiefile'] = str(cookies_file)

    override_artist = None
    override_title = None

    print(f"\n{Fore.CYAN}Запуск скачивания: {query}...{Style.RESET_ALL}")
    info_dict = None

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        try:
            info_dict = ydl.extract_info(search_target, download=True)
        except Exception as e:
            err_msg = str(e)
            if 'Sign in to confirm your age' in err_msg or 'inappropriate for some users' in err_msg:
                print(f"\n{Fore.YELLOW}⚠️ Видео защищено возрастным ограничением 18+ (Sign in to confirm your age).{Style.RESET_ALL}")
                print(f"{Fore.CYAN}🔍 Автоматический поиск открытой аудиоверсии трека...{Style.RESET_ALL}")

                # Извлекаем автора и название из веб-страницы
                author, title = extract_metadata_from_webpage(query)
                if not title and not is_url:
                    author, title = clean_title_and_artist(query)

                alt_query = f"{author} {title}".strip() if (author or title) else query
                print(f"{Fore.CYAN}Поиск альтернативного аудио: '{alt_query}'...{Style.RESET_ALL}")

                alt_ydl_opts = dict(ydl_opts)
                alt_ydl_opts['ignoreerrors'] = True

                with yt_dlp.YoutubeDL(alt_ydl_opts) as alt_ydl:
                    try:
                        s_info = alt_ydl.extract_info(f"ytsearch5:{alt_query} audio", download=False)
                        chosen_entry = None
                        for entry in s_info.get('entries', []):
                            if entry and entry.get('id'):
                                chosen_entry = entry
                                break

                        if chosen_entry:
                            print(f"{Fore.GREEN}✔ Найдена открытая аудиоверсия: {chosen_entry.get('title')} (ID: {chosen_entry.get('id')}){Style.RESET_ALL}")
                            info_dict = alt_ydl.extract_info(f"https://www.youtube.com/watch?v={chosen_entry.get('id')}", download=True)
                            if author:
                                override_artist = author
                            if title:
                                override_title = title
                        else:
                            print(f"{Fore.RED}Не удалось найти открытую версию трека.{Style.RESET_ALL}")
                            return None
                    except Exception as alt_err:
                        print(f"{Fore.RED}Ошибка альтернативного поиска: {alt_err}{Style.RESET_ALL}")
                        return None
            else:
                print(f"\n{Fore.RED}Ошибка загрузки с YouTube: {e}{Style.RESET_ALL}")
                return None

    # Если был поиск, берём только первый результат
    if 'entries' in info_dict and info_dict['entries']:
        info = info_dict['entries'][0]
    else:
        info = info_dict

    # Определяем исполнителя и название трека
    if override_artist and override_title:
        artist = override_artist
        title = override_title
    else:
        yt_artist = info.get('artist')
        yt_track = info.get('track')

        if yt_artist and yt_track:
            artist = yt_artist.strip()
            title = yt_track.strip()
        else:
            raw_title = info.get('title', 'Unknown Title')
            uploader = info.get('uploader') or info.get('channel') or 'Unknown Artist'
            artist, title = clean_title_and_artist(raw_title, uploader)

    duration_sec = int(info.get('duration') or 0)
    duration_str = format_duration(duration_sec)
    thumbnail_url = info.get('thumbnail')
    album = info.get('album') or "Single"

    # Временный скачанный MP3 файл
    downloaded_mp3 = temp_base.with_suffix('.mp3')
    if not downloaded_mp3.exists():
        # Резервный поиск
        candidates = list(output_dir.glob(f"temp_{temp_id}.*"))
        if candidates:
            downloaded_mp3 = candidates[0]
        else:
            print(f"{Fore.RED}Не удалось найти сконвертированный MP3 файл.{Style.RESET_ALL}")
            return None

    # Формируем красивое постоянное имя файла
    safe_artist = sanitize_filename(artist)
    safe_title = sanitize_filename(title)
    final_mp3_path = output_dir / f"{safe_artist} - {safe_title}.mp3"
    cover_path = output_dir / f"{safe_artist} - {safe_title}.jpg"
    lrc_path = output_dir / f"{safe_artist} - {safe_title}.lrc"

    # Переименовываем MP3
    if final_mp3_path.exists():
        final_mp3_path.unlink()
    downloaded_mp3.rename(final_mp3_path)

    # Скачиваем обложку
    if thumbnail_url:
        try:
            print(f"{Fore.CYAN}Скачивание обложки трека...{Style.RESET_ALL}")
            img_res = requests.get(thumbnail_url, timeout=15)
            if img_res.status_code == 200:
                with open(cover_path, 'wb') as f:
                    f.write(img_res.content)
                print(f"{Fore.GREEN}✔ Обложка сохранена: {cover_path.name}{Style.RESET_ALL}")
        except Exception as e:
            logger.warning(f"Не удалось скачать обложку: {e}")

    # Скачиваем текст песни (LRC)
    lyrics = fetch_lyrics_lrclib(title, artist, duration_sec)
    if lyrics:
        try:
            with open(lrc_path, 'w', encoding='utf-8') as f:
                f.write(lyrics)
            print(f"{Fore.GREEN}✔ Файл синхронизированного текста сохранен: {lrc_path.name}{Style.RESET_ALL}")
        except Exception as e:
            logger.warning(f"Ошибка сохранения .lrc файла: {e}")

    # Встраиваем теги и обложку внутрь MP3
    embed_mp3_metadata(final_mp3_path, cover_path, title, artist, album, lyrics)

    print(f"\n{Fore.GREEN}Готово локально:{Style.RESET_ALL}")
    print(f"  • Аудио:   {final_mp3_path.resolve()}")
    if cover_path.exists():
        print(f"  • Обложка: {cover_path.resolve()}")
    if lrc_path.exists():
        print(f"  • Текст:   {lrc_path.resolve()}")

    return {
        "title": title,
        "artist": artist,
        "album": album,
        "duration": duration_str,
        "duration_sec": duration_sec,
        "genre": "Other",
        "lyrics": lyrics,
        "mp3_path": final_mp3_path,
        "cover_path": cover_path if cover_path.exists() else None
    }


def upload_to_api(api_url: str, track_data: dict) -> bool:
    """
    Отправка трека в Go API (UploadTrack) по эндпоинту POST /api/music/upload
    multipart/form-data:
      - audio (файл)
      - cover (файл, опционально)
      - title, artist, album, genre, description, duration, lyrics
    """
    upload_url = f"{api_url.rstrip('/')}/api/music/upload"
    print(f"\n{Fore.CYAN}Отправка трека в ваш API: {upload_url}...{Style.RESET_ALL}")

    mp3_path = track_data["mp3_path"]
    cover_path = track_data["cover_path"]

    files = {}
    opened_files = []

    try:
        audio_file = open(mp3_path, 'rb')
        opened_files.append(audio_file)
        files['audio'] = (mp3_path.name, audio_file, 'audio/mpeg')

        if cover_path and cover_path.exists():
            cov_file = open(cover_path, 'rb')
            opened_files.append(cov_file)
            files['cover'] = (cover_path.name, cov_file, 'image/jpeg')

        data = {
            'title': track_data["title"],
            'artist': track_data["artist"],
            'album': track_data.get("album", ""),
            'genre': track_data.get("genre", "Other"),
            'description': f"Downloaded via MusicImporter",
            'duration': track_data["duration"],
            'lyrics': track_data.get("lyrics", "")
        }

        response = requests.post(upload_url, files=files, data=data, timeout=60)

        # Закрываем файлы
        for f in opened_files:
            try:
                f.close()
            except Exception:
                pass

        print(f"{Fore.CYAN}Статус ответа сервера: {response.status_code}{Style.RESET_ALL}")

        try:
            resp_json = response.json()
            if response.status_code in [200, 201] and resp_json.get("success"):
                print(f"{Fore.GREEN}✔ ТРЕК УСПЕШНО ЗАГРУЖЕН В ВАШУ СИСТЕМУ!{Style.RESET_ALL}")
                print(f"  • ID в базе:  {resp_json.get('id')}")
                print(f"  • Название:   {resp_json.get('title')}")
                print(f"  • Артист:     {resp_json.get('artist')}")
                print(f"  • Audio URL:  {resp_json.get('audio_url')}")
                print(f"  • Cover URL:  {resp_json.get('cover')}")
                return True
            else:
                err_msg = resp_json.get("error") or response.text
                print(f"{Fore.RED}Сервер вернул ошибку: {err_msg}{Style.RESET_ALL}")
                return False
        except Exception:
            if response.status_code in [200, 201]:
                print(f"{Fore.GREEN}✔ Трек успешно отправлен! Ответ сервера: {response.text[:200]}{Style.RESET_ALL}")
                return True
            else:
                print(f"{Fore.RED}Ошибка загрузки: HTTP {response.status_code} - {response.text[:200]}{Style.RESET_ALL}")
                return False

    except requests.exceptions.ConnectionError:
        print(f"{Fore.RED}✖ Не удалось подключиться к API: {upload_url}{Style.RESET_ALL}")
        print(f"{Fore.YELLOW}Убедитесь, что ваш Go-сервер запущен (например: go run main.go){Style.RESET_ALL}")
        return False
    except Exception as e:
        print(f"{Fore.RED}Ошибка при отправке запроса: {e}{Style.RESET_ALL}")
        return False
    finally:
        for f in opened_files:
            try:
                f.close()
            except Exception:
                pass


def main():
    print(f"{Fore.CYAN}=" * 70)
    print("   МУЗЫКАЛЬНЫЙ ЗАГРУЗЧИК & ИМПОРТЕР В ВАШ GO-СЕРВЕР")
    print("   (YouTube + LRCLIB Караоке -> Локальная папка -> /api/music/upload)")
    print("=" * 70 + Style.RESET_ALL)

    config = load_config()

    # 1. Выбор режима работы
    print("\nВыберите режим работы:")
    print(f"  {Fore.GREEN}[1]{Style.RESET_ALL} Скачать в папку и загрузить в API")
    print(f"  {Fore.GREEN}[2]{Style.RESET_ALL} Только скачать в папку (без API)")
    mode_choice = input("Ваш выбор (1 или 2, Enter = 1): ").strip()
    use_api = mode_choice != "2"

    current_api = config.get("api_url", "http://localhost:8080")
    if use_api:
        print(f"\nТекущий адрес вашего API сервера: {Fore.GREEN}{current_api}{Style.RESET_ALL}")
        new_api = input("Введите новый адрес (или Enter, чтобы оставить текущий): ").strip()
        if new_api:
            current_api = new_api
            config["api_url"] = current_api

    # 2. Настройка папки для сохранения
    current_dir = Path(config.get("output_dir", Path.home() / "Music" / "DownloadedTracks"))
    print(f"Папка для сохранения треков и текстов: {Fore.GREEN}{current_dir}{Style.RESET_ALL}")
    new_dir = input("Введите новую папку (или Enter, чтобы оставить текущую): ").strip()
    if new_dir:
        current_dir = Path(new_dir).expanduser()
        config["output_dir"] = str(current_dir)

    save_config(config)
    current_dir.mkdir(parents=True, exist_ok=True)

    print(f"\n{Fore.GREEN}Готово к работе!{Style.RESET_ALL}")

    # 3. Основной цикл
    while True:
        print(f"\n{Fore.CYAN}Введите название трека или ссылку на YouTube{Style.RESET_ALL}")
        print("(Пример: 'Nirvana - Smells Like Teen Spirit' или ссылка, либо 'q' для выхода):")
        query = input(f"{Fore.YELLOW}> {Style.RESET_ALL}").strip()

        if not query or query.lower() in ['q', 'exit', 'quit']:
            print(f"{Fore.CYAN}Завершение работы.{Style.RESET_ALL}")
            break

        # Скачиваем с YouTube + LRCLIB
        track_data = download_from_youtube(query, current_dir)
        if not track_data:
            continue

        # Загружаем в API, если выбран режим с API
        if use_api:
            upload_to_api(current_api, track_data)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(f"\n{Fore.YELLOW}Программа прервана пользователем.{Style.RESET_ALL}")
    except Exception as e:
        logger.error(f"Критическая ошибка: {e}")
        print(f"\n{Fore.RED}Произошла ошибка: {e}{Style.RESET_ALL}")
        if getattr(sys, "frozen", False):
            input("Нажмите Enter для выхода...")
