"""Telegram → Discord. Отдельная очередь событий для выделенного бота."""
import hashlib
import json
import re
import sqlite3
import time
from urllib.parse import urlsplit
from bridge import Problem, Rejected


def convert(post, cfg):
    if any(k in post for k in ('voice','video_note','media_group_id','document','audio','forward_origin')):
        return None
    raw = post.get('text') or post.get('caption','')
    # Telegram передаёт позиции ссылок и жирного текста в единицах UTF-16.
    buf = raw.encode('utf-16-le')
    marks = {}
    urls = []
    for e in post.get('entities') or post.get('caption_entities',[]):
        a = e['offset']*2
        b = a + e['length']*2
        if e['type']=='bold':
            marks[a] = '**'+marks.get(a,'')
            marks[b] = '**'+marks.get(b,'')
        if e['type']=='text_link' and e['url'].startswith(('https://','http://')):
            url = e['url']
            urls.append(url)
            marks[b] = marks.get(b,'')+' <'+url.replace('>','%3E')+'>'
    def twitch(url):
        try:
            u = urlsplit(url if '://' in url else 'https://'+url)
            return (u.hostname in ('twitch.tv','www.twitch.tv','m.twitch.tv')
                    and u.path.rstrip('/').lower()=='/'+cfg.twitch.lower())
        except ValueError:
            return False
    urls.extend(re.findall(r'(?<![\w./@-])(?:https?://)?(?:www\.|m\.)?twitch\.tv/[\w/-]+',raw,re.I))
    if not any(map(twitch,urls)):
        return None
    scheduled = re.search(r'(?<!\d)(?:[01]?\d|2[0-3])[:.][0-5]\d(?!\d)',raw) and re.search(
        r'\b(?:стрим\w*|эфир\w*|подруб\w*|запущу|мск)\b',raw,re.I)
    live = cfg.live and re.search(r'\b(?:запустил[аи]?|подрубил[аи]?|в эфире|стрим начался)\b',raw,re.I)
    if not (scheduled or live):
        return None
    for pos,mark in sorted(marks.items(),reverse=True):
        buf = buf[:pos]+mark.encode('utf-16-le')+buf[pos:]
    text = buf.decode('utf-16-le').replace('@everyone','@\u200beveryone').replace('@here','@\u200bhere')
    if cfg.role:
        text = f'<@&{cfg.role}> '+text
    if len(text.encode('utf-16-le'))>4000:
        raise Problem('Текст превышает лимит Discord. Опубликуй вручную.')
    file = (post.get('photo') or [None])[-1] or post.get('animation') or post.get('video')
    return text, file if cfg.media else None


class Incoming:
    def __init__(self,api):
        self.api = api
        self.cfg = api.cfg

    def discord(self, method, path, **kwargs):
        r = self.api.http.request(method,'https://discord.com/api/v10/'+path,
            headers={'Authorization':'Bot '+self.cfg.discord}, allow_redirects=False,
            timeout=(8,40),**kwargs)
        if r.status_code==429:
            self.api.delay = max(15,int(r.json().get('retry_after',30))+1)
            raise Rejected('Discord ограничил частоту. Повтор после паузы.')
        if not 200<=r.status_code<300:
            error = Rejected if 400<=r.status_code<500 else Problem
            raise error(f'Discord HTTP {r.status_code}. Проверь права бота и размер файла.')
        return r.json()

    def check(self):
        tg = self.api.tg
        if tg('getWebhookInfo',{}).get('url'):
            raise Problem('У бота активен webhook. Нужен отдельный Telegram-бот.')
        bot = tg('getMe',{})
        ch = tg('getChat',{'chat_id':self.cfg.target})
        self.chat = ch['id']
        member = tg('getChatMember',{'chat_id':self.chat,'user_id':bot['id']})
        if ch['type']!='channel' or member['status']!='administrator':
            raise Problem('Добавь Telegram-бота администратором канала.')
        dc = self.discord('GET','channels/'+self.cfg.channel)
        if dc['type'] not in (0,5):
            raise Problem('Выбери текстовый канал Discord или канал объявлений.')
        user = self.discord('GET','users/@me')
        if self.cfg.role:
            roles = self.discord('GET','guilds/'+dc['guild_id']+'/roles')
            if not any(r['id']==self.cfg.role and r['id']!=dc['guild_id'] for r in roles):
                raise Problem('Роль не найдена на сервере.')
        self.key = f"reverse:{self.chat}:{bot['id']}:{dc['id']}:{user['id']}"
        return ch['title']+' → #'+dc['name'], self.key

    def upload(self,file):
        limit = 10_000_000
        if file.get('file_size',0)>limit:
            raise Problem('Вложение больше 10 МБ.')
        path = self.api.tg('getFile',{'file_id':file['file_id']})['file_path']
        url = 'https://api.telegram.org/file/bot'+self.cfg.telegram+'/'+path
        with self.api.http.get(url,timeout=(8,30),stream=True,allow_redirects=False) as r:
            if r.status_code!=200:
                raise Problem('Ошибка загрузки вложения Telegram.')
            data = bytearray()
            for chunk in r.iter_content(65536):
                data.extend(chunk)
                if len(data)>limit:
                    raise Problem('Вложение больше 10 МБ.')
        return {'files[0]':(path.split('/')[-1],bytes(data))}

    def deliver(self,db,post,edit,log):
        src = str(post['message_id'])
        row = db.execute('SELECT dest,digest FROM inbound WHERE route=? AND src=?',(self.key,src)).fetchone()
        if (edit and (not row or not self.cfg.edits)) or (row and not edit):
            return
        if row and row[0] is None:
            log(f'Проверь пост {src} вручную. Повтор заблокирован.')
            return
        converted = convert(post,self.cfg)
        if not converted:
            return
        text,file = converted
        digest = hashlib.sha256((text+'\0'+(file['file_unique_id'] if file else '')).encode()).hexdigest()
        if row and row[1]==digest:
            return
        payload = {'content':text,'allowed_mentions':{'parse':[],
                   'roles':[self.cfg.role] if self.cfg.role and not row else []}}
        path = 'channels/'+self.cfg.channel+'/messages'
        if row:
            path += '/'+row[0]
            payload['attachments'] = []
        if file:
            payload['attachments'] = [{'id':0}]
            args = dict(data={'payload_json':json.dumps(payload)},files=self.upload(file))
        else:
            args = dict(json=payload)
        if not row:
            with db:
                db.execute('INSERT INTO inbound VALUES(?,?,NULL,?)',(self.key,src,digest))
        try:
            dest = self.discord('PATCH' if row else 'POST',path,**args)['id']
        except Rejected:
            if not row:
                with db:
                    db.execute('DELETE FROM inbound WHERE route=? AND src=?',(self.key,src))
            raise
        with db:
            db.execute('REPLACE INTO inbound VALUES(?,?,?,?)',(self.key,src,str(dest),digest))
        log(('Обновлено' if row else 'Опубликовано')+f' • Telegram {src} → Discord {dest}')

    def run(self,worker,path):
        import requests
        name,key = self.check()
        if not worker.route:
            worker.preview.emit('Проверено подключение • '+__import__('html').escape(name)+
                '\nПосле запуска ожидаются новые анонсы. Запись в Discord проверяется при отправке.')
            worker.verified.emit(key,name)
            return
        if worker.route!=key:
            raise Problem('Изменились каналы или боты. Повтори проверку.')
        db = sqlite3.connect(path)
        try:
            db.execute('CREATE TABLE IF NOT EXISTS inbound(route TEXT, src TEXT, dest TEXT, digest TEXT, PRIMARY KEY(route,src))')
            start = int(time.time())
            offset = None
            worker.note.emit('Подключено • '+name)
            while not worker.stop.is_set():
                self.api.delay = 15
                try:
                    worker.status.emit('Работает')
                    opts = {'timeout':10,'allowed_updates':'["channel_post","edited_channel_post"]'}
                    if offset is not None:
                        opts['offset'] = offset
                    updates = self.api.tg('getUpdates',opts)
                    for item in updates:
                        if worker.stop.is_set():
                            return
                        post = item.get('channel_post') or item.get('edited_channel_post')
                        if post and post['chat']['id']==self.chat and post.get('edit_date',post['date'])>=start:
                            try:
                                self.deliver(db,post,'edited_channel_post' in item,worker.note.emit)
                            except Problem as e:
                                if self.api.delay>15:
                                    raise
                                worker.note.emit(f"Пост {post['message_id']} • {e} Проверь вручную.")
                        offset = item['update_id']+1
                except (requests.RequestException,Problem) as e:
                    worker.status.emit('Повтор связи')
                    worker.note.emit(str(e) if isinstance(e,Problem) else 'Ошибка сети. Проверь доставку в Discord.')
                    worker.stop.wait(self.api.delay)
        finally:
            db.close()

