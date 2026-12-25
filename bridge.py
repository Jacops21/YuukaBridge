"""Правила отбора и журнал доставки. Здесь нет Qt и HTTP."""
import hashlib
import html
import re
import sqlite3
import time
from dataclasses import dataclass

SAMPLE = """<@&123456789> В **17:10 по МСК** стрим!! Очень хочется дальше собирать Шрека, в планах закончить его сегодня :D

📺 Твич – https://www.twitch.tv/yuukasan_
💗 ЮкаДроп (предложка) – https://t.me/yuukadrop_bot"""


class Problem(Exception):
    """Только безопасные для журнала сообщения."""


class Rejected(Problem):
    """Сервер явно отказал в запросе."""


@dataclass(frozen=True)
class Config:
    discord: str
    channel: str
    author: str
    telegram: str
    target: str
    twitch: str
    media: bool = True
    edits: bool = True
    clean: bool = True
    catchup: bool = False

    reverse: bool = False
    role: str = ''
    live: bool = False

    def validate(self):
        if self.reverse and not self.twitch:
            raise Problem('Укажи ник Twitch для отбора анонсов.')
        if self.reverse and self.role and not re.fullmatch(r'[0-9]{15,20}',self.role):
            raise Problem('ID роли должен быть числом.')
        for value in ((self.channel,) if self.reverse else (self.channel, self.author)):
            if not re.fullmatch(r'[0-9]{15,20}', value):
                raise Problem('Нужны числовые ID канала Discord и автора.')
        if not re.fullmatch(r'[\w.-]{30,}', self.discord, re.ASCII):
            raise Problem('Проверь токен Discord-бота.')
        if not re.fullmatch(r'\d+:[\w-]{25,}', self.telegram, re.ASCII):
            raise Problem('Проверь токен Telegram-бота.')
        if not re.fullmatch(r'@[a-zA-Z0-9_]{5,32}|-100\d+', self.target):
            raise Problem('Канал Telegram указывается как @имя или -100…')
        if self.twitch and not re.fullmatch(r'[a-zA-Z0-9_]{1,25}', self.twitch):
            raise Problem('Введи только ник Twitch без ссылки.')


def matches(m, cfg):
    if (m.get('type', 0) not in (0, 19) or m.get('webhook_id')
            or m['author']['id'] != cfg.author):
        return False
    if not cfg.twitch:
        return True
    pattern = r'https?://(?:www\.|m\.)?twitch\.tv/' + re.escape(cfg.twitch)
    return bool(re.search(pattern + r'/?(?=$|[\s?#>)!,.:])', m['content'], re.I))


def render(raw, clean=True):
    if clean:
        raw = re.sub(r'<@(?:[&!]?)\d+>|@(?:everyone|here)\b', '', raw)
    raw = re.sub(r'<a?:(\w+):\d+>', r':\1:', raw).strip()
    safe = html.escape(raw, quote=False)
    return re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', safe, flags=re.S)


def prepare(m, cfg):
    body = render(m['content'], cfg.clean)
    files = m.get('attachments', []) if cfg.media else []
    if len(files) > 1:
        raise Problem('Несколько вложений. Нужна ручная публикация.')
    if not files and not body:
        raise Problem('Пустой пост. Проверь Message Content Intent.')
    if len(html.unescape(re.sub('</?b>', '', body))) > 4096:
        raise Problem('Текст длиннее 4096 символов.')
    if files and len(html.unescape(re.sub('</?b>', '', body))) > 1024:
        raise Problem('Подпись длиннее 1024 символов.')
    file = files[0] if files else None
    if file and file.get('content_type','').split(';')[0] not in (
            'image/png', 'image/jpeg', 'image/gif', 'video/mp4'):
        raise Problem('Поддерживаются JPG, PNG, GIF и MP4.')
    return body, file


class Relay:
    def __init__(self, path, key, cfg, api, log):
        self.db = sqlite3.connect(path)
        self.db.execute('''CREATE TABLE IF NOT EXISTS sent(
            route TEXT, src TEXT, dest INTEGER, digest TEXT, PRIMARY KEY(route,src))''')
        self.db.execute('CREATE TABLE IF NOT EXISTS cursor(route TEXT PRIMARY KEY, last INTEGER)')
        self.key, self.cfg, self.api, self.log = key, cfg, api, log
        row = self.db.execute('SELECT last FROM cursor WHERE route=?', (key,)).fetchone()
        self.last = row[0] if row else None

    def scan(self, messages, first=False, stopped=lambda: False):
        batch = sorted(messages, key=lambda x: int(x['id']))
        if not batch:
            return
        top = int(batch[-1]['id'])
        if self.last is None or (first and not self.cfg.catchup):
            self.last = max(self.last or 0, top)
            self.log('История пропущена. Жду новые анонсы.')
        if len(batch) == 100 and int(batch[0]['id']) > self.last:
            self.log('Разрыв истории. Доступны только последние 100 сообщений.')
        retry = top
        for m in batch:
            if stopped():
                return
            src = m['id']
            row = self.db.execute('SELECT dest,digest FROM sent WHERE route=? AND src=?',
                                  (self.key, src)).fetchone()
            fresh = int(src) > self.last and (
                time.time() - ((int(src) >> 22) + 1420070400000)/1000 <= 21600)
            if row and row[0] is None:
                if first:
                    self.log(f'Проверь Telegram вручную • Discord {src}. Повтор заблокирован.')
                continue
            if (not row and not fresh) or (row and not self.cfg.edits):
                continue
            if not matches(m, self.cfg):
                continue
            try:
                self.deliver(m, row)
            except Problem as error:
                self.log(f'{src} • {error}')
                if not row:
                    retry = min(retry, int(src) - 1)
        self.last = max(self.last, retry)
        with self.db:
            self.db.execute('REPLACE INTO cursor VALUES(?,?)', (self.key, self.last))

    def deliver(self, m, row):
        src = m['id']
        body, file = prepare(m, self.cfg)
        stamp = hashlib.sha256((body + '\0' + (file['id'] if file else '')).encode()).hexdigest()
        stamp = ('m:' if file else 't:') + stamp
        if row and row[1] == stamp:
            return
        if row and bool(file) != bool(row[1].startswith('m:')):
            raise Problem('Изменился тип поста (с файлом / без). Исправь вручную.')
        data = self.api.download(file) if file else None
        if not row:
            with self.db:
                self.db.execute('INSERT INTO sent VALUES(?,?,NULL,?)', (self.key, src, ''))
        try:
            dest = self.api.publish(body, data, row[0] if row else None)
        except Rejected:
            if not row:
                with self.db:
                    self.db.execute('DELETE FROM sent WHERE route=? AND src=?', (self.key, src))
            raise
        with self.db:
            self.db.execute('REPLACE INTO sent VALUES(?,?,?,?)', (self.key, src, dest, stamp))
        self.log(('Обновлено' if row else 'Опубликовано') + f' • Discord {src} → Telegram {dest}')


