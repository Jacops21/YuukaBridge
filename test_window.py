"""Проверка цепочки от кнопки до запроса Telegram, без внешнего трафика."""
import time
import tempfile
import unittest
from unittest.mock import patch, Mock
from pathlib import Path

from app import QApplication, Window, QMessageBox, settings
from test_bridge import C, msg, F


class WindowTest(unittest.TestCase):
    def test_pipeline(self):
        app = QApplication.instance() or QApplication([])
        old = msg()
        new = msg(100,attachments=[F])
        history = [old]
        calls = []

        def response(data):
            r = Mock(status_code=200)
            r.json.return_value = data
            return r

        def post(url, **kwargs):
            method = url.split('/')[-1]
            calls.append((method, kwargs))
            result = {'getMe':{'id':7},'getChat':{'id':-100,'type':'channel','title':'Example'},
                      'getChatMember':{'can_post_messages':True},'sendPhoto':{'message_id':22}}
            return response({'ok':True,'result':result[method]})

        def get(url, **kwargs):
            if url == F['url']:
                r = response(None)
                r.iter_content.return_value = [b'test bytes']
                r.__enter__ = Mock(return_value=r)
                r.__exit__ = Mock(return_value=False)
                return r
            return response(history.copy())

        def until(predicate):
            end = time.time()+6
            while not predicate() and time.time()<end:
                app.processEvents()
                time.sleep(.02)
            self.assertTrue(predicate())

        def quick_wait(event, timeout):
            time.sleep(.1)
            return event.is_set()

        from threading import Event
        class FastEvent(Event):
            wait = quick_wait

        with tempfile.TemporaryDirectory() as root, patch.object(settings,'ROOT',Path(root)), \
                patch.object(settings,'load',return_value=({},False)), \
                patch('requests.Session.get',side_effect=get),patch('requests.Session.post',side_effect=post), \
                patch('app.Event',FastEvent),patch.object(QMessageBox,'question',return_value=QMessageBox.Yes):
            w = Window()
            try:
                for k, field in w.fields.items():
                    field.setText(getattr(C,k))
                w.test.click()
                until(lambda:w.worker is None)
                self.assertIsNotNone(w.checked)
                self.assertIn('Шрека',w.preview.toPlainText())
                self.assertEqual(len(calls),3)
                w.start.click()
                until(lambda:'История пропущена' in w.log.toPlainText())
                history.insert(0,new)
                until(lambda:'Опубликовано' in w.log.toPlainText())
                self.assertEqual(calls[-1][0],'sendPhoto')
                self.assertEqual(calls[-1][1]['files']['photo'][1], b'test bytes')
                self.assertIn('<b>17:10',calls[-1][1]['data']['caption'])
            finally:
                w.stop()
                until(lambda:w.worker is None)
                w.tray.hide()

