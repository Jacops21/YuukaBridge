"""HTTP-клиент. Никогда не выводим URL Telegram или заголовки в журнал."""
import json
from urllib.parse import urlsplit

import requests
from bridge import Problem, Rejected


class Api:
    def __init__(self, cfg):
        self.cfg = cfg
        self.http = requests.Session()
        self.http.headers['User-Agent'] = 'DiscordBot (https://discord.com/developers/docs, 1.0) YuukaBridge'
        self.chat = None
        self.delay = 15

    def history(self):
        r = self.http.get('https://discord.com/api/v10/channels/' + self.cfg.channel +
                          '/messages?limit=100', timeout=(6, 15), allow_redirects=False,
                          headers={'Authorization': 'Bot ' + self.cfg.discord})
        if r.status_code == 429:
            self.delay = max(15, int(float(r.json()['retry_after'])) + 1)
        if r.status_code != 200:
            raise Problem(f'Discord HTTP {r.status_code}. Проверь токен, ID и права чтения.')
        messages = r.json()
        if not messages:
            raise Problem('Нет истории. Добавь текст в Discord и проверь Read Message History.')
        if not any(m.get('content') or m.get('attachments') for m in messages):
            raise Problem('Нет содержимого. Включи Message Content Intent.')
        return messages

    def tg(self, method, fields, files=None):
        url = 'https://api.telegram.org/bot' + self.cfg.telegram + '/' + method
        r = self.http.post(url, data=fields, files=files, timeout=(8, 40), allow_redirects=False)
        result = r.json()
        if not result.get('ok'):
            code = result.get('error_code', r.status_code)
            if code == 429:
                self.delay = max(15, int(result.get('parameters', {}).get('retry_after', 30)) + 1)
            if method.startswith('edit') and 'message is not modified' in result.get('description',''):
                return {'message_id': fields['message_id']}
            kind = Rejected if 400 <= code < 500 else Problem
            raise kind(f'Telegram {code} • {method}. Проверь настройки, права и формат поста.')
        return result['result']

    def check(self):
        me = self.tg('getMe', {})
        channel = self.tg('getChat', {'chat_id': self.cfg.target})
        if channel['type'] != 'channel':
            raise Problem('Выбери именно канал Telegram.')
        self.chat = channel['id']
        member = self.tg('getChatMember', {'chat_id': self.chat, 'user_id': me['id']})
        if not member.get('can_post_messages'):
            raise Problem('Выдай боту право публиковать сообщения в канале.')
        return channel['title'], f'{self.cfg.channel}:{self.chat}:{me["id"]}'

    def download(self, file):
        url = urlsplit(file['url'])
        if url.scheme != 'https' or url.hostname not in ('cdn.discordapp.com','media.discordapp.net'):
            raise Problem('Неизвестный адрес вложения.')
        kind = {'image/gif':'animation', 'video/mp4':'video'}.get(file['content_type'].split(';')[0], 'photo')
        limit = (10 if kind == 'photo' else 50) * 1000000
        if file['size'] > limit:
            raise Problem('Вложение слишком большое.')
        with self.http.get(file['url'], stream=True, timeout=(6,20), allow_redirects=False) as r:
            if r.status_code != 200:
                raise Problem('Не удалось получить вложение Discord.')
            buf = bytearray()
            for chunk in r.iter_content(65536):
                buf.extend(chunk)
                if len(buf) > limit:
                    raise Problem('Превышен размер файла.')
        return kind, (file['filename'], bytes(buf), file['content_type'])

    def publish(self, body, data, dest):
        fields = {'chat_id':self.chat}
        files = None
        if dest:
            fields['message_id'] = dest
        if data:
            kind, upload = data
            files = {kind: upload}
            if dest:
                method = 'editMessageMedia'
                fields['media'] = json.dumps(dict(type=kind, media='attach://'+kind,
                                                  caption=body, parse_mode='HTML'))
            else:
                method = 'send' + kind.title()
                fields.update(caption=body, parse_mode='HTML')
        else:
            method = 'editMessageText' if dest else 'sendMessage'
            fields.update(text=body, parse_mode='HTML', link_preview_options='{"is_disabled":true}')
        return self.tg(method, fields, files)['message_id']

