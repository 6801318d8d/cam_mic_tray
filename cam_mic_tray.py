# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "pyside6-essentials",
#   "pycaw; sys_platform == 'win32'",
#   "comtypes; sys_platform == 'win32'",
# ]
# ///
"""Taskbar light for microphone and webcam use, a CSV log of every session, and an automatic
cut-off after N minutes of continuous use. Windows 11 and Linux (KDE Plasma, Fedora).

The light, in the notification area:
  - grey dot: nothing in use;
  - square blinking red/yellow with a microphone, a camera or both: something in use (hover it for the
    programs); a pulsing frame around every monitor (red microphone, blue webcam, magenta both)
    and a message at the top of each, above every window ("In use - Microphone: app.exe"); in the
    settings: frame shown or not, its thickness and pulse, the message shown or not, the colours;
  - black OFF: microphone or webcam cut off; menu "Reconnect microphone and webcam" restores them;
  - magenta "!": the devices cannot be read (see the error log), so a broken light never
    looks like "all off".
Menu: Settings, Reconnect microphone and webcam, Open log, Quit. A left click opens the settings.

Question and cut-off (settings: after N minutes, default 10, or never; X seconds, default 30):
after N minutes of continuous use of the microphone or the webcam, a window on top of the
others asks "Are you still using them?" with a countdown. "Yes" starts the N minutes again; "No",
closing the window, or no answer within X seconds turns everything off:
  - microphone: every microphone is muted (programs keep running and record silence);
  - webcam: the program streaming from it is closed, and so is any program that turns it on
    until "Reconnect".
"Reconnect" and "Quit" undo the cut, and so does the next start if the light was killed.

Files, in %LOCALAPPDATA%\\cam_mic_tray (Windows) or ~/.local/state/cam_mic_tray (Linux):
cam_mic_log.csv (one row per session, written when it ends), settings.json, errors.log.
How devices are read: backend_windows.py, backend_linux.py.

Run:  uv run --script cam_mic_tray.py   (Windows without a console: uvw run --gui-script ...)
Test: uv run --script cam_mic_tray.py --selftest
"""

import csv
import datetime
import json
import math
import os
import sys
import threading
import time
import traceback
from pathlib import Path

if sys.platform.startswith("linux"):
    # XWayland: the frame needs absolute positions and stay-on-top, which Wayland gives no window
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QLockFile, QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                               QMenu, QPushButton, QSpinBox, QSystemTrayIcon, QVBoxLayout, QWidget)

import backend_linux

if sys.platform == "win32":
    import backend_windows as backend
else:
    backend = backend_linux

DEVICES = {"microphone": "Microphone", "webcam": "Webcam"}
COLOURS = {"MIC": "#ff0000", "CAM": "#00a2ff", "M+C": "#ff00ff"}
TITLE = "Microphone and webcam light"
DIR = (Path(os.environ["LOCALAPPDATA"]) if sys.platform == "win32"
       else Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")) / "cam_mic_tray"
LOG, SETTINGS, ERRORS = DIR / "cam_mic_log.csv", DIR / "settings.json", DIR / "errors.log"
DEFAULTS = {"ask_after_minutes": 10, "answer_seconds": 30,  # minutes: None = never ask, never cut
            "frame": True, "frame_px": 16, "frame_pulse": True, "frame_colours": COLOURS, "note": True,
            "cut": {}}  # what "Reconnect" must undo
SNAPSHOT = {"sessions": frozenset(), "error": None}  # written by poll(), read by the Qt timer


def poll():
    """Thread: read the devices twice a second (COM and pactl stay off the interface's thread)."""
    started = False
    while True:
        try:
            if not started:
                backend.start()
                started = True
            SNAPSHOT.update(sessions=frozenset(backend.sessions()), error=None)
        except Exception:
            SNAPSHOT["error"] = traceback.format_exc()
        time.sleep(0.5)


def update(open_, current, now, name):
    """Open the sessions that appeared; close those that ended and return them as log rows."""
    for key in current - open_.keys():
        open_[key] = (now, name(key[2]))  # the program's path, read while it still runs
    return [(*open_.pop(key), now, key[0], key[1]) for key in open_.keys() - current]


def log(rows):
    DIR.mkdir(parents=True, exist_ok=True)
    new = not LOG.exists()
    with LOG.open("a", newline="", encoding="utf-8-sig") as f:  # BOM: Excel reads accents right
        w = csv.writer(f)
        if new:
            w.writerow(["start", "stop", "seconds", "type", "device", "program"])
        for start, program, stop, kind, device in rows:
            w.writerow([f"{start:%Y-%m-%d %H:%M:%S}", f"{stop:%Y-%m-%d %H:%M:%S}",
                        round((stop - start).total_seconds()), DEVICES[kind], device, program])


def error(text):
    DIR.mkdir(parents=True, exist_ok=True)
    with ERRORS.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}\n{text}\n")


def load_settings():
    try:
        return {**DEFAULTS, **json.loads(SETTINGS.read_text(encoding="utf-8"))}
    except (OSError, ValueError):
        return json.loads(json.dumps(DEFAULTS))  # a fresh copy of the nested dict


def save_settings(settings):
    DIR.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps(settings, indent=2), encoding="utf-8")


def icons():
    def square(text, bg, fg):
        pm = QPixmap(64, 64)
        pm.fill(QColor(bg))
        p = QPainter(pm)
        font = QFont("Arial")
        font.setBold(True)
        font.setPixelSize(40 if len(text) == 1 else 22)
        p.setFont(font)
        p.setPen(QColor(fg))
        p.drawText(pm.rect(), Qt.AlignmentFlag.AlignCenter, text)
        p.end()
        return QIcon(pm)

    def symbol(label, bg, fg):
        """A microphone, a camera, or both side by side, as large as the square: the tray shows it at ~20 px."""
        pm = QPixmap(64, 64)
        pm.fill(QColor(bg))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(fg), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.setBrush(QColor(fg))
        for kind, x, y, scale in {"MIC": [("mic", 0, 0, 1)], "CAM": [("cam", 0, 0, 1)],
                                  "M+C": [("mic", -2, 14, 0.55), ("cam", 29, 14, 0.55)]}[label]:
            p.save()
            p.translate(x, y)
            p.scale(scale, scale)
            if kind == "mic":
                p.drawRoundedRect(22, 4, 20, 32, 10, 10)  # capsule
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawArc(12, 12, 40, 36, 180 * 16, 180 * 16)  # the U around it
                p.drawLine(32, 48, 32, 58)
                p.drawLine(20, 58, 44, 58)
            else:
                p.drawRoundedRect(4, 18, 38, 28, 6, 6)  # body
                p.drawPolygon(QPolygon([QPoint(44, 32), QPoint(60, 20), QPoint(60, 44)]))  # lens
            p.restore()
        p.end()
        return QIcon(pm)

    idle = QPixmap(64, 64)
    idle.fill(Qt.GlobalColor.transparent)
    p = QPainter(idle)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#8a8a8a"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(18, 18, 28, 28)
    p.end()
    return {"idle": QIcon(idle), "error": square("!", "#ff00ff", "white"), "off": square("OFF", "black", "white"),
            **{(label, phase): symbol(label, *colours)
               for label in COLOURS for phase, colours in enumerate([("#e00000", "white"), ("#ffd800", "black")])}}


class Frame:
    """Click-through frame around every screen's work area (it can pulse), and a message at the top of each
    screen, above every window; in one colour, or hidden."""

    FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
             | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus)

    def __init__(self):
        self.sides, self.notes, self.key = [], [], None
        self.pulse = QTimer(interval=40, timeout=self.fade)

    def show(self, colour, t=16, pulse=False, sides=True, note=None):
        if (colour, t, pulse, sides, note) == self.key:
            return
        self.key, rects = (colour, t, pulse, sides, note), []
        screens = QGuiApplication.screens() if colour else []  # read each time: monitors come and go
        for r in (screen.availableGeometry() for screen in screens if sides):  # work area: the taskbar stays visible
            rects += [(r.left(), r.top(), r.width(), t), (r.left(), r.bottom() - t + 1, r.width(), t),
                      (r.left(), r.top(), t, r.height()), (r.right() - t + 1, r.top(), t, r.height())]
        while len(self.notes) < (len(screens) if note else 0):
            w = QLabel(None, self.FLAGS)
            w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            self.notes.append(w)
        for w in self.notes[len(screens) if note else 0:]:
            w.hide()
        for w, screen in zip(self.notes, screens if note else []):
            light = QColor(colour).lightness() > 140
            w.setStyleSheet(f"background-color: {colour}; color: {'black' if light else 'white'};"
                            " font-size: 16pt; font-weight: bold; padding: 6px 16px;")
            w.setText(note)
            w.adjustSize()
            r = screen.availableGeometry()
            w.move(r.center().x() - w.width() // 2, r.top() + (t if sides else 0) + 8)
            w.show()
            w.raise_()
        while len(self.sides) < len(rects):
            w = QWidget(None, self.FLAGS)
            w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            w.setAutoFillBackground(True)
            self.sides.append(w)
        for w in self.sides[len(rects):]:
            w.hide()
        for w, rect in zip(self.sides, rects):
            palette = w.palette()
            palette.setColor(QPalette.ColorRole.Window, QColor(colour))
            w.setPalette(palette)
            w.setGeometry(*rect)
            w.setWindowOpacity(1.0)
            w.show()
            w.raise_()
        if colour and pulse:
            self.pulse.start()
        else:
            self.pulse.stop()

    def fade(self):
        level = 0.65 + 0.35 * math.cos(time.monotonic() * math.pi)  # from 30% to 100% and back every 2 s
        for w in self.sides:
            if w.isVisible():
                w.setWindowOpacity(level)


class SettingsDialog(QDialog):
    def __init__(self, settings):
        super().__init__()
        self.setWindowTitle("Settings - " + TITLE)
        minutes = settings["ask_after_minutes"]
        self.minutes = QSpinBox(minimum=1, maximum=24 * 60, value=minutes or DEFAULTS["ask_after_minutes"],
                                suffix=" minutes of continuous use")
        self.seconds = QSpinBox(minimum=5, maximum=600, value=settings["answer_seconds"], suffix=" seconds")
        self.never = QCheckBox("Never ask, never turn off automatically")
        for box in (self.minutes, self.seconds):
            self.never.toggled.connect(box.setDisabled)
            box.setDisabled(minutes is None)
        self.never.setChecked(minutes is None)
        self.frame = QCheckBox("Show a frame around every monitor while they are in use", checked=settings["frame"])
        self.px = QSpinBox(minimum=1, maximum=50, value=settings["frame_px"], suffix=" px thick")
        self.pulse = QCheckBox("Animate the frame (it pulses)", checked=settings["frame_pulse"])
        self.note = QCheckBox("Show a message above every window while they are in use", checked=settings["note"])
        self.colours, colours = dict(settings["frame_colours"]), QHBoxLayout()
        colours.addWidget(QLabel("Colours (click to change):"))
        for label, name in (("MIC", "Microphone"), ("CAM", "Webcam"), ("M+C", "Both")):
            button = QPushButton(name)
            self.paint(button, label)
            button.clicked.connect(lambda checked=False, b=button, l=label: self.pick(b, l))
            colours.addWidget(button)
        for w in (self.px, self.pulse):
            self.frame.toggled.connect(w.setEnabled)
            w.setEnabled(settings["frame"])
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for w in (QLabel("Ask me whether I am still using the microphone and webcam after:"), self.minutes,
                  QLabel("and turn everything off if I do not answer Yes within:"), self.seconds, self.never,
                  QLabel("Turning off means: every microphone is muted (programs stay open and record\n"
                         "silence); the program using the webcam is closed, and so is any program that turns\n"
                         "it on again, until you choose \"Reconnect microphone and webcam\" in the menu."),
                  self.frame, self.px, self.pulse, self.note):
            layout.addWidget(w)
        layout.addLayout(colours)
        layout.addWidget(buttons)

    def paint(self, button, label):
        colour = QColor(self.colours[label])
        button.setStyleSheet(f"background-color: {colour.name()}; color: {'black' if colour.lightness() > 140 else 'white'};"
                             " padding: 4px 10px;")

    def pick(self, button, label):
        colour = QColorDialog.getColor(QColor(self.colours[label]), self, f"Frame colour: {button.text()}")
        if colour.isValid():
            self.colours[label] = colour.name()
            self.paint(button, label)

    def values(self):
        return {"ask_after_minutes": None if self.never.isChecked() else self.minutes.value(),
                "answer_seconds": self.seconds.value(), "frame": self.frame.isChecked(), "frame_px": self.px.value(),
                "frame_pulse": self.pulse.isChecked(), "frame_colours": self.colours, "note": self.note.isChecked()}


class Question(QDialog):
    """"Are you still using them?", above every window, without taking the keyboard."""

    def __init__(self, minutes, answer):
        super().__init__(None, Qt.WindowType.Dialog | Qt.WindowType.WindowStaysOnTopHint)
        self.setWindowTitle(TITLE)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)  # a key typed elsewhere must not answer
        font = self.font()
        font.setPointSize(font.pointSize() + 4)
        self.setFont(font)
        self.countdown = QLabel()
        yes, no = QPushButton("Yes, I am using them"), QPushButton("No, turn everything off")
        for button, said in ((yes, True), (no, False)):
            button.setAutoDefault(False)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda checked=False, said=said: answer(said))
        self.rejected.connect(lambda: answer(False))  # closed without "Yes"
        layout, row = QVBoxLayout(self), QHBoxLayout()
        layout.addWidget(QLabel(f"The microphone or the webcam has been on for {minutes} minutes.\nAre you still using them?"))
        layout.addWidget(self.countdown)
        row.addWidget(yes)
        row.addWidget(no)
        layout.addLayout(row)


class Light:
    def __init__(self, app):
        self.app, self.icons, self.frame = app, icons(), Frame()
        self.settings = load_settings()
        self.open = {}       # (kind, device, pid) -> (start, program)
        self.since = None    # since when microphone or webcam are in use without a break
        self.question, self.deadline = None, None
        self.closed = set()  # pids closed while the webcam is cut, warned once each
        self.tick, self.shown, self.last_error, self.dialog = 0, None, None, None
        self.tray = QSystemTrayIcon(self.icons["idle"])
        self.tray.setToolTip(TITLE)  # the first tooltip also finds our entry in NotifyIconSettings (Windows)
        menu = QMenu()
        menu.addAction("Settings...", self.show_settings)
        self.reconnect_action = menu.addAction("Reconnect microphone and webcam", self.reconnect)
        menu.addAction("Open log", open_log)
        menu.addSeparator()
        menu.addAction("Quit", self.quit)
        self.menu = menu
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: reason == QSystemTrayIcon.ActivationReason.Trigger and self.show_settings())
        self.tray.show()
        if self.settings["cut"]:
            self.reconnect()  # a cut left by a run that was killed
        self.reconnect_action.setEnabled(False)
        self.timer = QTimer(interval=500, timeout=self.step)
        self.timer.start()

    def step(self):
        self.tick += 1
        if (problem := SNAPSHOT["error"]) is not None:
            if problem != self.last_error:
                error(problem)
                self.last_error = problem
            self.tray.setIcon(self.icons["error"])
            self.tray.setToolTip(f"Light broken: see {ERRORS}"[:120])
            self.frame.show(None)
            self.shown = None
            return
        now = datetime.datetime.now().replace(microsecond=0)
        if rows := update(self.open, SNAPSHOT["sessions"], now, backend.program):
            log(rows)
        kinds, cut, minutes = {kind for kind, _, _ in self.open}, self.settings["cut"], self.settings["ask_after_minutes"]
        live = kinds - cut.keys()
        self.since = (self.since or now) if live else None
        if self.question:
            if not live:
                self.answer(True)  # turned off meanwhile: nothing to ask
            elif (left := (self.deadline - now).total_seconds()) <= 0:
                self.answer(False)
            else:
                self.question.countdown.setText(f"If you do not answer Yes, everything turns off in {left:.0f} seconds.")
        elif minutes and live and now - self.since >= datetime.timedelta(minutes=minutes):
            self.ask(minutes, now)
        if "webcam" in cut:
            self.close_webcam_users()
        live = kinds - cut.keys()
        label = ("M+C" if len(live) == 2 else "MIC" if "microphone" in live else "CAM") if live else None
        tip = using = "; ".join(sorted({f"{DEVICES[kind]}: {Path(program).name}"
                                        for (kind, _, _), (_, program) in self.open.items() if kind in live}))
        if cut:
            tip = f"Disconnected: {', '.join(DEVICES[k] for k in cut)} (menu: Reconnect)" + ("; " + tip if tip else "")
        if label:
            self.tray.setIcon(self.icons[label, self.tick % 2])
        elif (state := "off" if cut else "idle") != self.shown:
            self.tray.setIcon(self.icons[state])
        self.shown = "on" if label else "off" if cut else "idle"
        if (tip := tip[:120] or TITLE) != self.tray.toolTip():  # Windows caps tray tooltips at 127 characters
            self.tray.setToolTip(tip)
        s = self.settings
        self.frame.show(s["frame_colours"][label] if label and (s["frame"] or s["note"]) else None, s["frame_px"],
                        s["frame_pulse"], s["frame"], f"In use - {using}" if label and s["note"] else None)
        self.reconnect_action.setEnabled(bool(cut))
        if hasattr(backend, "promote") and self.tick <= 120 and self.tick % 10 == 1:
            backend.promote(TITLE)  # during the first minute: Explorer adds its entry a moment after the icon

    def ask(self, minutes, now):
        self.deadline = now + datetime.timedelta(seconds=self.settings["answer_seconds"])
        self.question = Question(minutes, self.answer)
        self.question.countdown.setText(
            f"If you do not answer Yes, everything turns off in {self.settings['answer_seconds']} seconds.")
        self.question.show()
        self.question.raise_()

    def answer(self, yes):
        question, self.question = self.question, None
        if question is None:  # already answered: hiding it below would not, but closing it would answer again
            return
        question.hide()
        question.deleteLater()
        if yes:
            self.since = datetime.datetime.now().replace(microsecond=0)  # another N minutes
        else:
            self.cut_all()

    def cut_all(self):
        cut = self.settings["cut"]
        if "microphone" not in cut:
            cut["microphone"] = backend.mute_microphones()
        cut["webcam"] = True  # step() closes every program that streams from a webcam
        save_settings(self.settings)
        self.tray.showMessage(TITLE, "Microphone and webcam turned off: microphones muted, webcam programs closed.\n"
                                     "To turn them on again: menu, Reconnect microphone and webcam.")

    def close_webcam_users(self):
        for kind, device, pid in list(self.open):
            if kind == "webcam" and pid != os.getpid() and pid not in self.closed:
                self.closed.add(pid)
                why = backend.close_program(pid)
                program = Path(self.open[kind, device, pid][1]).name
                self.tray.showMessage(TITLE, f"Webcam disconnected: {program} " +
                                      (f"not closed ({why})." if why else "closed.") +
                                      "\nMenu: Reconnect microphone and webcam.")

    def reconnect(self):
        cut = self.settings["cut"]
        if isinstance(cut.get("microphone"), list):
            backend.unmute_microphones(cut["microphone"])
        self.settings["cut"], self.closed = {}, set()
        save_settings(self.settings)
        self.since = None  # the count starts again

    def show_settings(self):
        if self.dialog:
            self.dialog.raise_()
            self.dialog.activateWindow()
            return
        self.dialog = SettingsDialog(self.settings)
        if self.dialog.exec():
            self.settings.update(self.dialog.values())
            save_settings(self.settings)
        self.dialog = None

    def quit(self):
        self.answer(True)  # an open question goes away without turning anything off
        log(update(self.open, set(), datetime.datetime.now().replace(microsecond=0), backend.program))
        if self.settings["cut"]:
            self.reconnect()
        self.tray.hide()
        self.app.quit()


def open_log():
    target = str(LOG if LOG.exists() else DIR)
    if sys.platform == "win32":
        os.startfile(target)
    else:
        os.spawnlp(os.P_NOWAIT, "xdg-open", "xdg-open", target)


def selftest():
    t0, t1 = datetime.datetime(2026, 1, 1, 10), datetime.datetime(2026, 1, 1, 10, 5)
    mic, cam, open_ = ("microphone", "Mic", 1), ("webcam", "Cam", 2), {}
    assert update(open_, {mic, cam}, t0, str) == [] and open_ == {mic: (t0, "1"), cam: (t0, "2")}
    assert update(open_, {cam}, t1, str) == [(t0, "1", t1, "microphone", "Mic")]
    assert update(open_, set(), t1, str) == [(t0, "2", t1, "webcam", "Cam")] and not open_
    sources = [{"index": 1, "name": "alsa_output.pci.analog-stereo.monitor", "description": "Monitor of Speakers",
                "monitor_of_sink": "alsa_output.pci.analog-stereo", "properties": {"device.class": "monitor"}},
               {"index": 2, "name": "alsa_input.usb-cam.mono", "description": "USB Camera Mic",
                "monitor_of_sink": None, "properties": {"device.class": "sound"}}]
    outputs = [{"source": 2, "corked": False, "properties": {"application.process.id": "123"}},
               {"source": 1, "corked": False, "properties": {"application.process.id": "124"}},  # records the speakers
               {"source": 2, "corked": True, "properties": {"application.process.id": "125"}}]  # paused
    assert backend_linux.mic_streams(sources, outputs) == {("microphone", "USB Camera Mic", 123)}
    assert backend.program(os.getpid()) != f"PID {os.getpid()}"
    app = QApplication.instance() or QApplication([])
    custom = {**DEFAULTS, "ask_after_minutes": None, "frame": False, "frame_px": 12, "frame_pulse": False,
              "frame_colours": {**COLOURS, "CAM": "#00ff00"}, "note": False}
    for settings in (DEFAULTS, custom):  # the settings window gives back what it was given
        assert {**settings, **SettingsDialog(settings).values()} == settings
    reader = threading.Thread(target=poll, daemon=True)  # as in the light: a thread of its own
    reader.start()
    time.sleep(2)
    assert SNAPSHOT["error"] is None, SNAPSHOT["error"]
    print(f"selftest ok; in use now: {set(SNAPSHOT['sessions']) or 'nothing'}")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
        sys.exit()
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # closing the settings must not end the light
    DIR.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(DIR / "instance.lock"))
    if not lock.tryLock(0):  # one light, one log writer
        sys.exit()
    sys.excepthook = lambda *exc: error("".join(traceback.format_exception(*exc)))  # pythonw has no console
    threading.Thread(target=poll, daemon=True).start()
    light = Light(app)
    sys.exit(app.exec())
