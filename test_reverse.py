import sqlite3
import unittest
from dataclasses import replace
from unittest.mock import Mock
from reverse import Incoming, convert
from test_bridge import C
from bridge import Problem

R = replace(C, reverse=True,author='',role='3'*18)
URL = 'https://twitch.tv/yuukasan_'
POST = dict(text='В 17:10 по МСК стрим!! '+URL,message_id=7)


class ReverseTests(unittest.TestCase):
    def test_filter(self):
        R.validate()
        for text in ['Фанарт '+URL,'Запустила! '+URL,'В 17:10 стрим '+URL+'2','В 17:10 стрим']:
            self.assertIsNone(convert(dict(text=text),R))
        self.assertTrue(convert(dict(text='Запустила! '+URL),replace(R,live=True)))
        self.assertTrue(convert(POST,R))

    def test_caption(self):
        p = dict(caption='🌿 17:10 стрим 📺',photo=[{'file_id':'a'}],caption_entities=[
            dict(type='bold',offset=3,length=5),dict(type='text_link',offset=15,length=2,url=URL)])
        body,file = convert(p,R)
        self.assertIn('**17:10**',body)
        self.assertIn(URL,body)
        self.assertEqual(file['file_id'],'a')
        self.assertIsNone(convert(dict(p,media_group_id=2),R))

    def test_send_edit(self):
        a = Incoming(Mock(cfg=R))
        a.key='test'
        a.discord=Mock(return_value={'id':'55'})
        db=sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        db.execute('CREATE TABLE inbound(route TEXT,src TEXT,dest TEXT,digest TEXT, PRIMARY KEY(route,src))')
        for _ in range(2):
            a.deliver(db,POST,False,Mock())
        a.discord.assert_called_once()
        self.assertEqual(a.discord.call_args.kwargs['json']['allowed_mentions'],{'parse':[],'roles':[R.role]})
        a.deliver(db,dict(POST,text=POST['text']+'!'),True,Mock())
        self.assertEqual(a.discord.call_args.args[0],'PATCH')
        self.assertTrue(a.discord.call_args.args[1].endswith('/55'))
        self.assertFalse(a.discord.call_args.kwargs['json']['allowed_mentions']['roles'])

    def test_webhook(self):
        api=Mock(cfg=R)
        api.tg.return_value={'url':'active'}
        with self.assertRaises(Problem):
            Incoming(api).check()

    def test_legacy(self):
        self.assertFalse(C.reverse)
        with self.assertRaises(Problem):
            replace(R,twitch='').validate()

