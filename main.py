import websocket
import requests
import time
import threading
import os
import sys

CHAT_TOKEN = os.getenv('CHAT_TOKEN')
API_TOKEN = os.getenv('API_TOKEN')
CLIENT_ID = os.getenv('CLIENT_ID')
BROADCASTER_ID = os.getenv('BROADCASTER_ID')
CHANNEL = os.getenv('CHANNEL')
BOT_NICK = os.getenv('BOT_NICK')

USER_COOLDOWN = 60
CHANNEL_COOLDOWN = 30

print("=== ПРОВЕРКА ПЕРЕМЕННЫХ ===")
print(f"CHANNEL: '{CHANNEL}'")
print(f"BOT_NICK: '{BOT_NICK}'")
print(f"BROADCASTER_ID: '{BROADCASTER_ID}'")
print(f"CLIENT_ID: {'OK' if CLIENT_ID else 'НЕТ'}")
print(f"API_TOKEN: {'OK' if API_TOKEN else 'НЕТ'}")
print(f"CHAT_TOKEN: {'OK' if CHAT_TOKEN else 'НЕТ'}")
print("===========================")

if not all([CHAT_TOKEN, API_TOKEN, CLIENT_ID, BROADCASTER_ID, CHANNEL, BOT_NICK]):
    print("ОШИБКА: Не все переменные найдены!")
    sys.exit(1)

last_channel_clip = 0
user_cooldowns = {}
chat_ws = None

def is_stream_live():
    url = 'https://api.twitch.tv/helix/streams'
    headers = {'Authorization': f'Bearer {API_TOKEN}', 'Client-Id': CLIENT_ID}
    params = {'user_id': BROADCASTER_ID}
    try:
        response = requests.get(url, headers=headers, params=params)
        if response.status_code == 200:
            return len(response.json().get('data', [])) > 0
        return False
    except Exception as e:
        print(f'Ошибка проверки стрима: {e}')
        return False

def create_clip(user_name):
    global last_channel_clip, user_cooldowns
    current_time = time.time()
    if current_time - last_channel_clip < CHANNEL_COOLDOWN:
        remaining = int(CHANNEL_COOLDOWN - (current_time - last_channel_clip))
        send_message(f'⏳ {user_name}, подожди ещё {remaining} сек.')
        return
    if user_name in user_cooldowns:
        if current_time - user_cooldowns[user_name] < USER_COOLDOWN:
            remaining = int(USER_COOLDOWN - (current_time - user_cooldowns[user_name]))
            send_message(f'⏳ {user_name}, подожди ещё {remaining} сек.')
            return
    if not is_stream_live():
        send_message(f'❌ {user_name}, стрим сейчас не идёт.')
        return
    url = 'https://api.twitch.tv/helix/clips'
    headers = {'Authorization': f'Bearer {API_TOKEN}', 'Client-Id': CLIENT_ID}
    params = {'broadcaster_id': BROADCASTER_ID}
    try:
        response = requests.post(url, headers=headers, params=params)
        if response.status_code == 202:
            last_channel_clip = current_time
            user_cooldowns[user_name] = current_time
            data = response.json()
            edit_url = data['data'][0]['edit_url']
            view_url = edit_url.replace('/edit', '')
            send_message(f'🎬 {view_url}')
            print(f'🎬 Клип создан: {view_url}')
        elif response.status_code == 401:
            send_message('❌ Ошибка авторизации.')
        elif response.status_code == 403:
            send_message('❌ У бота нет прав модератора.')
        else:
            send_message(f'❌ Ошибка: {response.status_code}')
    except Exception as e:
        send_message('❌ Техническая ошибка.')
        print(f'Исключение: {e}')

def send_message(message):
    global chat_ws
    if chat_ws:
        try:
            chat_ws.send(f'PRIVMSG #{CHANNEL} :{message}\r\n')
        except Exception as e:
            print(f'Ошибка отправки сообщения: {e}')

def on_message(ws, message):
    if message.startswith('PING'):
        ws.send('PONG :tmi.twitch.tv\r\n')
        return
    if message.startswith('@'):
        tags_end = message.find(' ')
        if tags_end != -1:
            message = message[tags_end+1:]
    if 'PRIVMSG' in message:
        parts = message.split(' ')
        if len(parts) >= 4:
            user = parts[0].split('!')[0][1:]
            text = ' '.join(parts[3:])[1:]
            print(f'[{user}]: {text}')
            if text.strip().lower().startswith('!clip'):
                threading.Thread(target=create_clip, args=(user,)).start()

def on_error(ws, error):
    print(f'Ошибка WebSocket: {error}')

def on_close(ws, close_status_code, close_msg):
    print(f'Соединение закрыто (код: {close_status_code}, причина: {close_msg})')
    print('Попытка переподключения через 5 секунд...')
    time.sleep(5)
    start_bot()

def on_open(ws):
    global chat_ws
    chat_ws = ws
    print(f'✅ Бот подключился к каналу #{CHANNEL} как {BOT_NICK}')
    ws.send('CAP REQ :twitch.tv/membership twitch.tv/tags twitch.tv/commands\r\n')
    ws.send(f'PASS {CHAT_TOKEN}\r\n')
    ws.send(f'NICK {BOT_NICK}\r\n')
    ws.send(f'JOIN #{CHANNEL}\r\n')

def start_bot():
    global chat_ws
    print('Запуск бота...')
    websocket.enableTrace(False)
    ws_app = websocket.WebSocketApp(
        'wss://irc-ws.chat.twitch.tv:443',
        on_open=on_open,
        on_message=on_message,
        on_error=on_error,
        on_close=on_close
    )
    chat_ws = ws_app
    ws_app.run_forever()

if __name__ == '__main__':
    start_bot()
