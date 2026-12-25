import sys
import time
from pathlib import Path
from threading import Event

import requests
from PySide6.QtCore import QThread, Signal, QLockFile, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (QApplication, QWidget, QLabel, QPushButton, QLineEdit,
    QCheckBox, QVBoxLayout, QHBoxLayout, QFormLayout, QTextBrowser, QPlainTextEdit,
    QMessageBox, QSystemTrayIcon, QMenu, QTabWidget, QScrollArea)

import settings
from bridge import Config, Relay, Problem, SAMPLE, matches, render, prepare
from network import Api
from reverse import Incoming

ICON = Path(__file__).with_name('yuuka.svg')
STYLE = """
QWidget {background:#f3f8f5; color:#163c34; font:10pt 'Segoe UI';}
QLabel#title {font:bold 20pt 'Segoe UI';}
QLabel#tag {color:#3565b1; font:bold 10pt 'Segoe UI';}
QLabel#muted {color:#48685f;}
QLineEdit,QPlainTextEdit,QTextBrowser {background:white;border:1px solid #c9ded6;
border-radius:8px;padding:7px;selection-background-color:#3766ad;}
QLineEdit:focus {border:1px solid #267860;}
QPushButton {background:#e1eee8;padding:10px 15px;border-radius:8px;font-weight:600;}
QPushButton:hover {background:#c9e6db;}
QPushButton#primary {background:#12664f;color:white;}
QPushButton#primary:hover {background:#10483f;}
QPushButton:disabled,QLineEdit:disabled,QCheckBox:disabled {color:#819891;}
QPushButton#primary:disabled {background:#deebe5;}
QTabWidget::pane,QScrollArea {border:0;}
QTabBar::tab {padding:9px 16px;border-bottom:2px solid #dfece7;}
QTabBar::tab:selected {color:#145c49;border-bottom:3px solid #147758;font-weight:bold;}
QCheckBox {spacing:8px;padding:3px;}
QMenu::item {padding:8px 18px;} QMenu::item:selected {background:#c9e6db;}
"""


class Worker(QThread):
    note = Signal(str)
    preview = Signal(str)
    verified = Signal(str, str)
    status = Signal(str)

    def __init__(self, cfg, route):
        super().__init__()
        self.cfg, self.route = cfg, route
        self.stop = Event()

    def run(self):
        api = Api(self.cfg)
        relay = None
        try:
            if self.cfg.reverse:
                try:
                    Incoming(api).run(self, settings.ROOT / 'journal.db')
                except Problem as e:
                    self.note.emit(str(e))
                except requests.RequestException:
                    self.note.emit('Ошибка подключения к Telegram или Discord.')
                return
            while not self.stop.is_set():
                api.delay = 15
                try:
                    if relay is None:
                        name, key = api.check()
                        if self.route and self.route != key:
                            raise Problem('Канал или бот изменился. Повтори проверку.')
                    messages = api.history()
                    if not self.route:
                        example = next((m for m in messages if matches(m, self.cfg)), None)
                        if example:
                            body, file = prepare(example, self.cfg)
                            self.preview.emit(body + ('\n\n[Вложение • ' + file['content_type'].split(';')[0] + ']' if file else ''))
                        else:
                            self.preview.emit('Совпадений среди последних 100 сообщений нет.')
                        self.verified.emit(key, name)
                        return
                    first = relay is None
                    if first:
                        relay = Relay(settings.ROOT / 'journal.db', key, self.cfg, api, self.note.emit)
                        self.note.emit('Подключено • ' + name)
                    self.status.emit('Работает')
                    relay.scan(messages, first, self.stop.is_set)
                except (Problem, requests.RequestException) as e:
                    self.status.emit('Ошибка связи')
                    self.note.emit(str(e) if isinstance(e, Problem) else
                                   'Ошибка сети. При обрыве отправки проверь пост в Telegram.')
                    if not self.route:
                        return
                    api.delay = max(api.delay, 30)
                self.stop.wait(api.delay)
        except Exception as e:
            self.note.emit('Остановлено • ' + type(e).__name__ + '. Проверь настройки и журнал.')
        finally:
            api.http.close()
            if relay:
                relay.db.close()


def label(text, style='muted'):
    obj = QLabel(text)
    obj.setObjectName(style)
    obj.setTextFormat(Qt.PlainText)
    obj.setWordWrap(True)
    return obj


class Window(QWidget):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('YuukaBridge')
        self.resize(690, 860)
        self.worker = self.checked = None
        self.quitting = False
        self.fields, self.flags = {}, {}
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        panel = QWidget()
        scroll.setWidget(panel)
        main = QVBoxLayout(panel)
        main.setContentsMargins(19,12,19,14)
        main.setSpacing(12)
        head = QHBoxLayout()
        logo = QLabel()
        logo.setPixmap(QApplication.windowIcon().pixmap(52,52))
        head.addWidget(logo)
        head.addWidget(label('YuukaBridge','title'),1)
        self.state = label('Остановлено','tag')
        head.addWidget(self.state)
        main.addLayout(head)
        from PySide6.QtWidgets import QComboBox
        self.direction = QComboBox()
        self.direction.addItems(['Discord   →   Telegram','Telegram   →   Discord'])
        self.direction.setStyleSheet('QComboBox {padding:8px; background:white; font-weight:bold;}')
        main.addWidget(self.direction)
        self.tabs = QTabWidget()
        main.addWidget(self.tabs)
        form, options, demo = QWidget(), QWidget(), QWidget()
        self.tabs.addTab(form, 'Подключение')
        self.tabs.addTab(options, 'Правила')
        self.tabs.addTab(demo, 'Предпросмотр')
        grid = QFormLayout(form)
        grid.setVerticalSpacing(10)
        grid.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for key, title, hint in [
            ('discord','Токен бота','Discord Developer Portal → Bot'),
            ('channel','ID канала','Канал с анонсами'),
            ('author','ID автора','Чьи сообщения пересылать'),
            ('role','ID роли','Необязательно • роль для уведомления'),
            ('telegram','Токен бота','Из @BotFather'),
            ('target','Канал','@username или -100…')]:
            if key in ('discord','telegram'):
                grid.addRow(label('01    DISCORD' if key=='discord' else '02    TELEGRAM','tag'))
            field = self.fields[key] = QLineEdit()
            if key in ('discord','telegram'):
                field.setEchoMode(QLineEdit.Password)
            field.setPlaceholderText(hint)
            grid.addRow(title, field)
        self.grid = grid
        self.hint = label('')
        grid.addRow(self.hint)
        opts = QVBoxLayout(options)
        opts.addWidget(label('Пересылать только посты со ссылкой на этот Twitch','tag'))
        self.fields['twitch'] = QLineEdit('yuukasan_')
        opts.addWidget(self.fields['twitch'])
        self.rule = label('')
        opts.addWidget(self.rule)
        for key, title in [('media','Переносить одно фото, GIF или MP4'),
                           ('edits','Обновлять ранее отправленные посты'),
                           ('clean','Убирать упоминания Discord'),
                           ('catchup','Досылать пропущенное за последние 6 часов'),
                           ('live','Также пересылать «Запустила!» со ссылкой'),
                           ('auto','Запускать пересылку при входе в Windows')]:
            check = self.flags[key] = QCheckBox(title)
            check.setChecked(key not in ('auto','catchup','live'))
            opts.addWidget(check)
        opts.addWidget(label('Нажми «Сохранить», чтобы применить автозапуск. Первый запуск всегда пропускает историю.'))
        opts.addStretch()
        view = QVBoxLayout(demo)
        self.caption = label('Пример • без подключения','tag')
        view.addWidget(self.caption)
        self.preview = QTextBrowser()
        view.addWidget(self.preview)
        self.show_post(render(SAMPLE), True)
        view.addWidget(label('Здесь показан текст. Вложение обозначается подписью.'))
        buttons = QHBoxLayout()
        main.addLayout(buttons)
        for attr, text, slot in [('save','Сохранить',self.persist),('test','Проверить',self.verify),
                                 ('start','Запустить',self.begin),('halt','Стоп',self.stop)]:
            btn = QPushButton(text)
            setattr(self, attr, btn)
            btn.clicked.connect(slot)
            buttons.addWidget(btn)
        self.start.setObjectName('primary')
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(150)
        self.log.setMinimumHeight(98)
        main.addWidget(self.log)
        main.addWidget(label('Токены хранятся в профиле Windows. При работе крестик сворачивает окно в трей.'))
        self.tray = QSystemTrayIcon(QApplication.windowIcon(), self)
        menu = QMenu(self)
        menu.addAction('Открыть',self.restore)
        menu.addAction('Завершить',self.quit_now)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(lambda reason: self.restore() if reason==QSystemTrayIcon.Trigger else None)
        self.tray.setToolTip('YuukaBridge')
        self.tray.show()
        self.direction.currentIndexChanged.connect(self.change)
        self.change()
        self.busy(False)
        try:
            saved, auto = settings.load()
            self.direction.setCurrentIndex(int(saved.get('reverse',False)))
            for k, v in saved.items():
                if k in self.fields:
                    self.fields[k].setText(v)
                elif k in self.flags:
                    self.flags[k].setChecked(v)
            self.flags['auto'].setChecked(bool(auto))
            if '--startup' in sys.argv and auto and isinstance(auto,str):
                self.launch(self.config(),auto)
                return
        except Exception:
            self.note('Не удалось открыть настройки. Заполни поля заново.')
        self.note('Проверь правила, затем нажми «Проверить». Пример доступен без токенов.')

    def change(self):
        rev = bool(self.direction.currentIndex())
        self.checked = None
        self.grid.setRowVisible(self.fields['author'], not rev)
        self.grid.setRowVisible(self.fields['role'], rev)
        self.flags['live'].setVisible(rev)
        for k in ('clean','catchup'):
            self.flags[k].setVisible(not rev)
        self.rule.setText('Нужны время, слова о стриме и ссылка Twitch. Только новые посты.' if rev else 'Пустое поле пропускает все посты выбранного автора.')
        self.hint.setText('Нужен отдельный бот Telegram. В Discord нужны права отправлять сообщения и файлы.' if rev else 'Проверка читает историю. Публикаций не будет.')
        self.show_post('Пример • текст в Discord<br>В <b>17:10 по МСК</b> стрим!!<br>https://www.twitch.tv/yuukasan_' if rev else render(SAMPLE),True)
        self.caption.setText('Пример • без подключения')

    def restore(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def note(self, text):
        self.log.appendPlainText(time.strftime('%H:%M:%S   ') + text)

    def show_post(self, body, sample=False):
        if not sample:
            self.caption.setText('Последнее совпадение • без отправки')
            self.tabs.setCurrentIndex(2)
        self.preview.setHtml('<div style="font-size:12pt;">'+body.replace('\n','<br>')+'</div>')

    def config(self):
        cfg = Config(reverse=bool(self.direction.currentIndex()), **{k:f.text().strip() for k,f in self.fields.items()},
                     **{k:c.isChecked() for k,c in self.flags.items() if k!='auto'})
        cfg.validate()
        return cfg

    def persist(self):
        try:
            auto = self.flags['auto'].isChecked()
            if not auto:
                settings.startup(False)
            cfg = self.config()
            route = False
            if auto:
                if not self.checked or self.checked[0]!=cfg:
                    raise Problem('Сначала проверь подключение для автозапуска.')
                route = self.checked[1]
                if QMessageBox.question(self,'Автозапуск','Включать пересылку при входе в Windows в канал «'+self.checked[2]+'»?') != QMessageBox.Yes:
                    return
            settings.save(cfg, route)
            if auto:
                settings.startup(True)
            self.note('Настройки сохранены.')
        except Problem as e:
            self.note(str(e))
        except Exception:
            self.note('Ошибка сохранения. Проверь доступ к профилю Windows.')

    def verify(self):
        self.checked = None
        try:
            self.launch(self.config(),None)
        except Problem as e:
            self.note(str(e))

    def ready(self,key,name):
        self.checked = self.worker.cfg,key,name
        self.note('Подключение проверено • '+name+' • отправки не было.')

    def begin(self):
        try:
            cfg = self.config()
            if not self.checked or self.checked[0]!=cfg:
                raise Problem('Сначала нажми «Проверить» для текущих настроек.')
            _, key, name = self.checked
            mode = 'Ссылка Twitch • '+cfg.twitch if cfg.twitch else 'Все сообщения автора'
            if cfg.reverse:
                mode += '\nИспользуется очередь обновлений Telegram-бота. Нужен отдельный бот.'
                if cfg.role:
                    mode += '\nУведомить роль '+cfg.role
            if QMessageBox.question(self,self.direction.currentText(),
                f'Канал «{name}» ({cfg.target})\n{mode}\nВключить пересылку?') == QMessageBox.Yes:
                self.launch(cfg,key)
        except Problem as e:
            self.note(str(e))

    def busy(self, active):
        for obj in [self.direction,*self.fields.values(), *self.flags.values(), self.save,self.start,self.test]:
            obj.setEnabled(not active)
        self.halt.setEnabled(active)

    def launch(self,cfg,route):
        self.busy(True)
        self.state.setText('Подключение…' if route else 'Проверка…')
        w = self.worker = Worker(cfg, route)
        w.note.connect(self.note)
        w.status.connect(self.state.setText)
        w.preview.connect(self.show_post)
        w.verified.connect(self.ready)
        w.finished.connect(self.finished)
        w.start()

    def finished(self):
        self.worker = None
        self.busy(False)
        self.state.setText('Остановлено')
        if self.quitting:
            QTimer.singleShot(0,self.close)

    def stop(self):
        if self.worker:
            self.worker.stop.set()
            self.state.setText('Остановка…')

    def quit_now(self):
        self.quitting = True
        self.close()

    def closeEvent(self,event):
        if self.worker:
            event.ignore()
            if not self.quitting and QSystemTrayIcon.isSystemTrayAvailable():
                self.hide()
            else:
                self.quitting = True
                self.stop()
        else:
            self.tray.hide()
            event.accept()
            QApplication.quit()


if __name__ == '__main__':
    app = QApplication(sys.argv)
    app.setStyle('Fusion')
    app.setStyleSheet(STYLE)
    app.setWindowIcon(QIcon(str(ICON)))
    settings.ROOT.mkdir(parents=True,exist_ok=True)
    lock = QLockFile(str(settings.ROOT/'running.lock'))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        QMessageBox.information(None,'YuukaBridge','Приложение уже открыто или профиль занят. Проверь трей.')
        sys.exit()
    window = Window()
    if not window.worker or not QSystemTrayIcon.isSystemTrayAvailable():
        window.show()
    sys.exit(app.exec())
