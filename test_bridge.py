import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import requests
import settings
from bridge import Config, SAMPLE, Relay, render, matches, prepare, Problem, Rejected
from network import Api

C = Config('x'*55,'1'*18,'2'*18,'123:'+'y'*35,'@example','yuukasan_')
F = dict(content_type='image/jpeg', id='41', filename='fox.jpg', size=120,
         url='https://cdn.discordapp.com/attachments/1/fox.jpg')


def msg(offset=0, **changes):
    snowflake = ((int(time.time()*1000)-1420070400000) << 22) + offset
    return dict(dict(id=str(snowflake), author={'id':C.author}, content=SAMPLE), **changes)


class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.api = Mock()
        self.api.publish.return_value = 81
        self.r = self.open(C)
        self.old = msg(-100)
        self.new = msg(100)
        self.r.scan([self.old], True)

    def open(self,cfg):
        r = Relay(self.root/'test.db','a',cfg,self.api,Mock())
        self.addCleanup(r.db.close)
        return r

    def test_format(self):
        body = render(SAMPLE+' <script> & @here')
        self.assertIn('<b>17:10 по МСК</b>',body)
        self.assertNotIn('@',body)
        self.assertIn('&lt;script&gt; &amp;',body)

    def test_filter(self):
        self.assertTrue(matches(self.new,C))
        for m in (msg(author={'id':'1'}),msg(webhook_id='3'),msg(content=SAMPLE.replace('yuukasan_', 'yuukasan_2'))):
            self.assertFalse(matches(m,C))

    def test_history_and_restart(self):
        self.api.publish.assert_not_called()
        self.r.scan([self.new,self.old])
        self.r.scan([self.new])
        self.open(C).scan([self.new],True)
        self.api.publish.assert_called_once()

    def test_edit(self):
        self.r.scan([self.new])
        self.new['content'] += '!'
        self.r.scan([self.new])
        self.assertEqual(self.api.publish.call_args.args[2],81)

    def test_missed(self):
        self.open(replace(C,catchup=True)).scan([self.new],True)
        self.api.publish.assert_called_once()

    def test_skip(self):
        self.open(C).scan([self.new],True)
        self.api.publish.assert_not_called()

    def test_old(self):
        self.r.last = 0
        self.r.scan([msg(id='12345')])
        self.api.publish.assert_not_called()

    def test_uncertain(self):
        self.api.publish.side_effect = requests.Timeout()
        with self.assertRaises(requests.Timeout):
            self.r.scan([self.new])
        self.r.scan([self.new])
        self.api.publish.assert_called_once()

    def test_explicit_rejection(self):
        self.api.publish.side_effect = [Rejected('400'), 88]
        self.r.scan([self.new])
        self.r.scan([self.new])
        self.assertEqual(self.api.publish.call_count,2)

    def test_attachment(self):
        self.new['attachments'] = [F]
        self.r.scan([self.new])
        self.new['attachments'] = [dict(F,url='new signature')]
        self.r.scan([self.new])
        self.api.publish.assert_called_once()
        self.api.download.assert_called_once_with(F)

    def test_manual(self):
        for m in (msg(attachments=[F,F]), msg(content='x'*1025,attachments=[F])):
            with self.assertRaises(Problem):
                prepare(m,C)

    def test_dpapi(self):
        C.validate()
        settings.save(C,False,self.root)
        self.assertNotIn(C.discord.encode(), (self.root/'settings.bin').read_bytes())
        self.assertEqual(settings.load(self.root)[0]['telegram'],C.telegram)

    def test_methods(self):
        api = Api(C)
        api.tg = Mock(return_value={'message_id':7})
        for media, method in [('photo','Photo'), ('video','Video'), ('animation','Animation'), (None,'Message')]:
            data = (media,('a',b'file')) if media else None
            api.publish('hello',data,None)
            self.assertEqual(api.tg.call_args.args[0],'send'+method)
            api.publish('hi',data,7)
            self.assertEqual(api.tg.call_args.args[0],'editMessageMedia' if data else 'editMessageText')

    def test_access(self):
        api = Api(C)
        api.tg = Mock(side_effect=[{'id':1},{'type':'channel','id':-100,'title':'T'},{}])
        with self.assertRaises(Problem):
            api.check()

    def test_urls(self):
        with self.assertRaises(Problem):
            Api(C).download(dict(F,url='https://example.com/fox.jpg'))


if __name__ == '__main__':
    unittest.main()

