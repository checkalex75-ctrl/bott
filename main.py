import os
import sys
import time
import threading
import logging

import requests
import websocket

# -----------------------------------------------------------------------------
# Railway environment variables
# -----------------------------------------------------------------------------
CHAT_TOKEN = os.getenv("CHAT_TOKEN", "").strip()
API_TOKEN = os.getenv("API_TOKEN", "").strip()
CLIENT_ID = os.getenv("CLIENT_ID", "").strip()
BROADCASTER_ID = os.getenv("BROADCASTER_ID", "").strip()
CHANNEL = os.getenv("CHANNEL", "").strip().lstrip("#").lower()
BOT_NICK = os.getenv("BOT_NICK", "").strip().lower()

# Cooldowns (seconds)
USER_COOLDOWN = 60
CHANNEL_COOLDOWN = 30

# Twitch API / IRC settings
TWITCH_API_BASE = "https://api.twitch.tv/helix"
TWITCH_IRC_URL = "wss://irc-ws.chat.twitch.tv:443"
REQUEST_TIMEOUT = 15
MAX_TITLE_LENGTH = 140

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("twitch-clip-bot")

# Twitch IRC expects PASS oauth:<token>. The Helix API expects Bearer <token>
# without the oauth: prefix.
if CHAT_TOKEN and not CHAT_TOKEN.startswith("oauth:"):
    CHAT_TOKEN = f"oauth:{CHAT_TOKEN}"
if API_TOKEN.startswith("oauth:"):
    API_TOKEN = API_TOKEN[len("oauth:"):]

if not all((CHAT_TOKEN, API_TOKEN, CLIENT_ID, BROADCASTER_ID, CHANNEL, BOT_NICK)):
    logger.error("Не заданы все обязательные Railway Variables.")
    logger.error(
        "Нужны: CHAT_TOKEN, API_TOKEN, CLIENT_ID, BROADCASTER_ID, CHANNEL, BOT_NICK"
    )
    sys.exit(1)

logger.info("Конфигурация загружена: канал #%s, бот %s", CHANNEL, BOT_NICK)

last_channel_clip = 0.0
user_cooldowns = {}
cooldown_lock = threading.Lock()
chat_ws = None
chat_ws_lock = threading.Lock()


def api_headers():
    return {
        "Authorization": f"Bearer {API_TOKEN}",
        "Client-Id": CLIENT_ID,
    }


def is_stream_live():
    """Return True if the configured broadcaster is currently live."""
    url = f"{TWITCH_API_BASE}/streams"
    try:
        response = requests.get(
            url,
            headers=api_headers(),
            params={"user_id": BROADCASTER_ID},
            timeout=REQUEST_TIMEOUT,
        )
        if response.status_code != 200:
            logger.error(
                "Не удалось проверить стрим: HTTP %s — %s",
                response.status_code,
                response.text[:500],
            )
            return False
        return bool(response.json().get("data"))
    except requests.RequestException:
        logger.exception("Ошибка при проверке статуса стрима")
        return False
    except ValueError:
        logger.exception("Twitch вернул некорректный JSON при проверке стрима")
        return False


def send_message(message):
    """Send a message to the configured Twitch chat."""
    with chat_ws_lock:
        ws = chat_ws

    if ws is None:
        logger.warning("Не могу отправить сообщение: IRC-соединение не готово")
        return

    try:
        ws.send(f"PRIVMSG #{CHANNEL} :{message}\r\n")
    except Exception:
        logger.exception("Ошибка отправки сообщения в Twitch чат")


def create_clip(user_name, clip_title=None):
    """Create a Twitch clip, optionally using the title supplied after !clip."""
    global last_channel_clip

    now = time.time()

    # Check and reserve cooldowns atomically so simultaneous chat messages
    # cannot all pass the cooldown check.
    with cooldown_lock:
        channel_remaining = CHANNEL_COOLDOWN - (now - last_channel_clip)
        if channel_remaining > 0:
            send_message(f"⏳ {user_name}, подожди ещё {int(channel_remaining)} сек.")
            return

        user_last_clip = user_cooldowns.get(user_name.lower(), 0.0)
        user_remaining = USER_COOLDOWN - (now - user_last_clip)
        if user_remaining > 0:
            send_message(f"⏳ {user_name}, подожди ещё {int(user_remaining)} сек.")
            return

        # Reserve the channel cooldown before starting the API work.
        last_channel_clip = now
        user_cooldowns[user_name.lower()] = now

    if not is_stream_live():
        send_message(f"❌ {user_name}, стрим сейчас не идёт или Twitch API недоступен.")
        # Allow another attempt immediately if no clip was created.
        with cooldown_lock:
            last_channel_clip = 0.0
            user_cooldowns.pop(user_name.lower(), None)
        return

    params = {"broadcaster_id": BROADCASTER_ID}
    if clip_title:
        # The Helix Create Clip endpoint accepts title as a query parameter.
        params["title"] = clip_title[:MAX_TITLE_LENGTH]

    try:
        response = requests.post(
            f"{TWITCH_API_BASE}/clips",
            headers=api_headers(),
            params=params,
            timeout=REQUEST_TIMEOUT,
        )

        if response.status_code == 202:
            data = response.json().get("data", [])
            if not data:
                send_message("⚠️ Twitch принял запрос, но не вернул данные клипа.")
                logger.error("Ответ Create Clip без data: %s", response.text[:500])
                return

            clip_id = data[0].get("id")
            edit_url = data[0].get("edit_url")
            clip_url = f"https://clips.twitch.tv/{clip_id}" if clip_id else None

            if clip_url:
                title_note = f" Название: «{params['title']}»." if params.get("title") else ""
                send_message(f"🎬 Клип создаётся: {clip_url}{title_note}")
                logger.info("Клип создан: %s (запросил %s)", clip_url, user_name)
            elif edit_url:
                send_message(f"🎬 Клип создаётся: {edit_url}")
                logger.info("Клип создан: %s (запросил %s)", edit_url, user_name)
            else:
                send_message("🎬 Twitch принял запрос на создание клипа.")
            return

        if response.status_code == 401:
            send_message("❌ Ошибка авторизации Twitch. Проверь API_TOKEN и разрешение clips:edit.")
        elif response.status_code == 403:
            send_message("❌ Twitch запретил создание клипа. Проверь настройки клипов канала и права токена.")
        elif response.status_code == 400:
            send_message("❌ Twitch отклонил запрос. Возможно, название не прошло проверку или клипы недоступны.")
        else:
            send_message(f"❌ Twitch API вернул ошибку HTTP {response.status_code}.")

        logger.error("Create Clip error HTTP %s: %s", response.status_code, response.text[:1000])

    except requests.RequestException:
        send_message("❌ Не удалось связаться с Twitch API. Попробуй позже.")
        logger.exception("Ошибка запроса Create Clip")
    except (ValueError, KeyError, IndexError):
        send_message("❌ Twitch вернул неожиданный ответ при создании клипа.")
        logger.exception("Не удалось обработать ответ Create Clip")


def parse_privmsg(message):
    """Parse an IRC PRIVMSG and return (username, message_text), or None."""
    # Twitch messages can include IRC tags before the prefix.
    if message.startswith("@"):
        _, separator, message = message.partition(" ")
        if not separator:
            return None

    if " PRIVMSG " not in message:
        return None

    prefix, separator, trailing = message.partition(" PRIVMSG ")
    if not separator or " :" not in trailing:
        return None

    username = prefix.split("!", 1)[0].lstrip(":").strip()
    _, _, message_text = trailing.partition(" :")
    if not username:
        return None

    return username, message_text


def on_message(ws, message):
    if message.startswith("PING"):
        ws.send("PONG :tmi.twitch.tv\r\n")
        return

    parsed = parse_privmsg(message)
    if not parsed:
        return

    user, text = parsed
    logger.info("[%s]: %s", user, text)

    # Accept both '!clip' and '!clip A cool moment'. Only the first word
    # is treated as the command; everything after it becomes the title.
    command_parts = text.strip().split(maxsplit=1)
    if not command_parts or command_parts[0].lower() != "!clip":
        return

    clip_title = command_parts[1].strip() if len(command_parts) > 1 else None
    if clip_title == "":
        clip_title = None

    threading.Thread(
        target=create_clip,
        args=(user, clip_title),
        daemon=True,
    ).start()


def on_error(ws, error):
    logger.error("Ошибка WebSocket: %s", error)


def on_close(ws, close_status_code, close_msg):
    global chat_ws
    with chat_ws_lock:
        if chat_ws is ws:
            chat_ws = None
    logger.warning(
        "Соединение с Twitch закрыто (код: %s, причина: %s)",
        close_status_code,
        close_msg,
    )


def on_open(ws):
    global chat_ws
    with chat_ws_lock:
        chat_ws = ws

    logger.info("Бот подключается к каналу #%s как %s", CHANNEL, BOT_NICK)
    ws.send("CAP REQ :twitch.tv/membership twitch.tv/tags twitch.tv/commands\r\n")
    ws.send(f"PASS {CHAT_TOKEN}\r\n")
    ws.send(f"NICK {BOT_NICK}\r\n")
    ws.send(f"JOIN #{CHANNEL}\r\n")


def start_bot():
    """Keep the IRC connection alive and reconnect after disconnects."""
    while True:
        logger.info("Запуск Twitch Clip Bot...")
        ws_app = websocket.WebSocketApp(
            TWITCH_IRC_URL,
            on_open=on_open,
            on_message=on_message,
            on_error=on_error,
            on_close=on_close,
        )

        try:
            ws_app.run_forever(ping_interval=60, ping_timeout=20)
        except Exception:
            logger.exception("Неожиданная ошибка WebSocket")

        logger.warning("Повторное подключение через 5 секунд...")
        time.sleep(5)


if __name__ == "__main__":
    start_bot()
