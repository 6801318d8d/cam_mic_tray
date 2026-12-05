# /// script
# requires-python = ">=3.12"
# dependencies = [
#   "pyside6-essentials",
#   "pycaw; sys_platform == 'win32'",
#   "comtypes; sys_platform == 'win32'",
#   "python-xlib; sys_platform == 'linux'",
# ]
# ///
"""Taskbar light for microphone, webcam and screen-sharing use, a CSV log of every session, and an
optional cut-off after N minutes of continuous use. Windows 11 and Linux (KDE Plasma, GNOME).

The light, in the notification area:
  - grey dot: nothing in use;
  - square blinking red/yellow with a screen, a camera or a microphone: something in use, the first of
    these in that order (hover it for all the programs); a pulsing frame around every monitor (red
    microphone, blue webcam, orange screen sharing, magenta several)
    and a message at the top of each, above every window ("In use", then each program after the icons
    of the devices it uses); in the
    settings: frame shown or not, its thickness and pulse, the message shown or not, the colours,
    an alarm (off by default) that sounds every N minutes while something is in use, and how long a
    program must keep copying the screen piece by piece (GDI, X11) to count as sharing it (default 3 s);
  - black OFF: devices cut off; menu "Reconnect microphone, webcam and screen" restores them;
  - magenta "!": the devices cannot be read (see the error log), so a broken light never
    looks like "all off".
Menu: Settings, Reconnect microphone, webcam and screen, Open log, Quit. A left click opens the settings.

Question and cut-off (settings: off by default; after N minutes, 10 suggested; X seconds, default 30):
after N minutes of continuous use of the microphone, the webcam or screen sharing, a window on top of the
others asks "Are you still using them?" with a countdown. "Yes" starts the N minutes again; "No",
closing the window, or no answer within X seconds turns everything off:
  - microphone: every microphone is muted (programs keep running and record silence);
  - webcam and screen sharing: the programs using them are closed, and so is any program that
    turns them on until "Reconnect".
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
import struct
import sys
import tempfile
import threading
import time
import traceback
import wave
from pathlib import Path

if sys.platform.startswith("linux"):
    # XWayland: the frame needs absolute positions and stay-on-top, which Wayland gives no window
    os.environ.setdefault("QT_QPA_PLATFORM", "xcb")

from PySide6.QtCore import QLockFile, QPoint, QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QIcon, QPainter, QPalette, QPen, QPixmap, QPolygon
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QDialog, QFrame, QHBoxLayout, QLabel, QMenu,
                               QPushButton, QScrollArea, QSpinBox, QSystemTrayIcon, QToolButton, QVBoxLayout, QWidget)

import backend_linux

if sys.platform == "win32":
    import backend_windows as backend
else:
    backend = backend_linux

DEVICES = {"microphone": "Microphone", "webcam": "Webcam", "screen": "Screen"}
LABELS = {"microphone": "MIC", "webcam": "CAM", "screen": "SCR"}  # keys of COLOURS and of the tray icons
COLOURS = {"MIC": "#ff0000", "CAM": "#00a2ff", "SCR": "#ff8c00", "M+C": "#ff00ff"}  # M+C: several devices
TITLE = "Microphone and webcam light"
DIR = (Path(os.environ["LOCALAPPDATA"]) if sys.platform == "win32"
       else Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")) / "cam_mic_tray"
LOG, SETTINGS, ERRORS, ALARM = (DIR / "cam_mic_log.csv", DIR / "settings.json", DIR / "errors.log",
                                DIR / "alarm.wav")
DEFAULTS = {"ask_after_minutes": None, "answer_seconds": 30,  # minutes: None = never ask, never cut
            # off by default: closing the program of a video call surprises whoever did not switch it on
            "frame": True, "frame_px": 16, "frame_pulse": True, "frame_colours": COLOURS, "note": True,
            "alarm": False, "alarm_minutes": 5,
            "screen_read_seconds": 3,  # screen reads (GDI, X11, screencopy) count as sharing once they last this long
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
                if warning := getattr(backend, "WARNING", None):  # a watch that cannot run: said once, not "broken"
                    error(warning)
            SNAPSHOT.update(sessions=frozenset(backend.sessions()), error=None)
        except Exception:
            SNAPSHOT["error"] = traceback.format_exc()
        time.sleep(0.5)


def update(open_, current, now, name):
    """Open the sessions that appeared; close those that ended and return them as log rows."""
    for key in current - open_.keys():
        open_[key] = (now, name(key[2]))  # the program's path, read while it still runs
    return [(*open_.pop(key), now, key[0], key[1]) for key in open_.keys() - current]


READS = {"GDI", "X11", "Screencopy"}  # screen reads, reported one by one, or screenshots (grim on Hyprland)


def steady(first, current, now, seconds):
    """current without the screen reads (GDI, X11) seen for less than `seconds` in a row: a single read, such as the
    one Thunderbird or Firefox makes when it opens a page, is not screen sharing. first: key -> when first seen."""
    for key in first.keys() - current:
        del first[key]
    for key in current:
        if key[1] in READS:
            first.setdefault(key, now)
    return {key for key in current if key[1] not in READS or now - first[key] >= seconds}


def gdi_state(member, admin, joined, warning):
    """The settings' row on GDI captures (Windows): the light, its text, and whether to offer joining
    Performance Log Users. member, admin: in_group() now; joined: backend JOINED; warning: backend WARNING."""
    yes, no = '<span style="color:#1e8e3e">\u2714</span> ', '<span style="color:#d93025">\u2718</span> '
    if member:
        return yes + "In the group", warning or "Your account is in the Performance Log Users group, so Windows lets " \
            "the light read its event traces and see them.", False
    if joined == 0:
        return yes + "Added", "Your account is now in the Performance Log Users group. Sign out and sign in again: " \
            "the light sees them from then on.", False
    why = ("You refused Windows' administrator prompt. " if joined == 1223
           else f"Joining failed (error {joined}). " if joined else "")
    now = ("The light runs as administrator, so it sees them now. " if admin and not warning
           else "The light does not see them now. ")
    return no + "Not in the group", why + now + "Without administrator rights, it sees them only if your account is " \
        "in the Performance Log Users group: joining asks for an administrator's approval, then sign out and in.", True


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


def alarm_sound():
    """The alarm, three two-tone beeps (1.2 s), written once as a WAV file; its path."""
    if not ALARM.exists():
        rate, samples, n = 22050, [], 22050 // 10
        for _ in range(3):
            for freq in (880, 1320):  # 0.1 s each, faded in and out over 200 samples: no clicks
                samples += [int(14000 * min(1, i / 200, (n - i) / 200) * math.sin(2 * math.pi * freq * i / rate))
                            for i in range(n)]
            samples += [0] * (rate // 5)
        DIR.mkdir(parents=True, exist_ok=True)
        with wave.open(str(ALARM), "wb") as f:
            f.setnchannels(1)
            f.setsampwidth(2)
            f.setframerate(rate)
            f.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return ALARM


def alarm_due(next_at, on, now, minutes):
    """(ring now?, next alarm time): every N minutes from when something comes into use, while the alarm is on."""
    if not on:
        return False, None
    if next_at is None:
        return False, now + datetime.timedelta(minutes=minutes)
    if now < next_at:
        return False, next_at
    return True, now + datetime.timedelta(minutes=minutes)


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

    idle = QPixmap(64, 64)
    idle.fill(Qt.GlobalColor.transparent)
    p = QPainter(idle)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor("#8a8a8a"))
    p.setPen(Qt.PenStyle.NoPen)
    p.drawEllipse(18, 18, 28, 28)
    p.end()
    return {"idle": QIcon(idle), "error": square("!", "#ff00ff", "white"), "off": square("OFF", "black", "white"),
            **{(label, phase): QIcon(symbol(label, *colours))
               for label in LABELS.values() for phase, colours in enumerate([("#e00000", "white"), ("#ffd800", "black")])}}


def symbol(label, bg, fg, radius=0):
    """One device drawn as large as the square (the tray shows it at ~20 px): microphone, camera, screen,
    or "+" for several; the tray icons, and the colour swatches of the settings."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(bg))
    p.drawRoundedRect(pm.rect(), radius, radius)
    p.setPen(QPen(QColor(fg), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.setBrush(QColor(fg))
    if label == "MIC":
        p.drawRoundedRect(22, 4, 20, 32, 10, 10)  # capsule
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(12, 12, 40, 36, 180 * 16, 180 * 16)  # the U around it
        p.drawLine(32, 48, 32, 58)
        p.drawLine(20, 58, 44, 58)
    elif label == "CAM":
        p.drawRoundedRect(4, 18, 38, 28, 6, 6)  # body
        p.drawPolygon(QPolygon([QPoint(44, 32), QPoint(60, 20), QPoint(60, 44)]))  # lens
    elif label == "SCR":
        p.drawRoundedRect(6, 8, 52, 34, 4, 4)  # display
        p.drawLine(32, 44, 32, 53)  # stand
        p.drawLine(18, 56, 46, 56)
    else:
        p.drawLine(32, 14, 32, 50)
        p.drawLine(14, 32, 50, 32)
    p.end()
    return pm


class Frame:
    """Click-through frame around every screen's work area (it can pulse), and a message at the top of each
    screen, above every window; in one colour, or hidden."""

    # on Linux (XWayland) KWin lists Tool windows on Plasma's taskbar; unmanaged windows stay off it, still on top
    FLAGS = (Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint
             | Qt.WindowType.WindowTransparentForInput | Qt.WindowType.WindowDoesNotAcceptFocus
             | (Qt.WindowType.X11BypassWindowManagerHint if sys.platform.startswith("linux") else Qt.WindowType.Widget))

    def __init__(self):
        self.sides, self.notes, self.key = [], [], None
        self.pulse = QTimer(interval=40, timeout=self.fade)

    def show(self, colour, t=16, pulse=False, sides=True, note=None):
        """note: ((program, (kind, ...)), ...), shown as "In use" and each program after its devices' icons."""
        if (colour, t, pulse, sides, note) == self.key:
            return
        self.key, rects = (colour, t, pulse, sides, note), []
        screens = QGuiApplication.screens() if colour else []  # read each time: monitors come and go
        for r in (screen.availableGeometry() for screen in screens if sides):  # work area: the taskbar stays visible
            rects += [(r.left(), r.top(), r.width(), t), (r.left(), r.bottom() - t + 1, r.width(), t),
                      (r.left(), r.top(), t, r.height()), (r.right() - t + 1, r.top(), t, r.height())]
        while len(self.notes) < (len(screens) if note else 0):
            w = QFrame(None, self.FLAGS, objectName="note")
            w.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            QHBoxLayout(w).setContentsMargins(16, 6, 16, 6)
            self.notes.append(w)
        for w in self.notes[len(screens) if note else 0:]:
            w.hide()
        for w, screen in zip(self.notes, screens if note else []):
            ink = "black" if QColor(colour).lightness() > 140 else "white"
            w.setStyleSheet(f"QFrame#note {{ background-color: {colour}; }}"
                            f" QLabel {{ color: {ink}; font-size: 16pt; font-weight: bold; }}")
            w.hide()  # labels added to a visible widget show up later, and adjustSize() would miss them (off-centre)
            self.fill(w.layout(), note, ink, screen.devicePixelRatio())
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

    @staticmethod
    def fill(row, note, ink, dpr):
        """The message's words and icons, drawn for the screen's pixel ratio so they stay sharp."""
        while row.count():
            if (item := row.takeAt(0)).widget():
                item.widget().setParent(None)
        row.addWidget(QLabel("In use"))
        side = round(26 * dpr)
        for program, kinds in note:
            row.addSpacing(20)
            for kind in kinds:
                pm = symbol(LABELS[kind], "transparent", ink).scaled(side, side, Qt.AspectRatioMode.KeepAspectRatio,
                                                                      Qt.TransformationMode.SmoothTransformation)
                pm.setDevicePixelRatio(dpr)
                row.addWidget(QLabel(pixmap=pm, accessibleName=DEVICES[kind]))
            row.addSpacing(2)
            row.addWidget(QLabel(program))

    def fade(self):
        level = 0.65 + 0.35 * math.cos(time.monotonic() * math.pi)  # from 30% to 100% and back every 2 s
        for w in self.sides:
            if w.isVisible():
                w.setWindowOpacity(level)


def text(words, points=0, bold=False, secondary=False):
    """A label in the platform's font: some points larger or smaller, semibold, or in the grey of secondary text."""
    w = QLabel(words, wordWrap=True)
    font = w.font()
    font.setPointSizeF(font.pointSizeF() + points)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    w.setFont(font)
    if secondary:
        palette = w.palette()
        for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):  # disabled keeps its own grey
            grey = palette.color(group, QPalette.ColorRole.WindowText)
            grey.setAlphaF(0.65)  # contrast 6:1 or more, on light and dark themes
            palette.setColor(group, QPalette.ColorRole.WindowText, grey)
        w.setPalette(palette)
    return w


class Switch(QCheckBox):
    """An on/off switch: a check box drawn as a pill, so keyboard and screen readers treat it as one."""

    def sizeHint(self):
        return QSize(50, 28)

    def hitButton(self, pos):
        return self.rect().contains(pos)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        group = QPalette.ColorGroup.Normal if self.isEnabled() else QPalette.ColorGroup.Disabled
        ink, accent = self.palette().color(group, QPalette.ColorRole.WindowText), self.palette().color(group, QPalette.ColorRole.Accent)
        track = QRectF(4, (self.height() - 20) / 2, 42, 20)
        if self.isChecked():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(accent)
        else:
            p.setPen(QPen(ink, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(track, 10, 10)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self.palette().color(group, QPalette.ColorRole.HighlightedText) if self.isChecked() else ink)
        p.drawEllipse(QPointF(track.right() - 10 if self.isChecked() else track.left() + 10, track.center().y()), 6, 6)
        if self.hasFocus() and self.window().testAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange):
            p.setPen(QPen(ink, 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(track.adjusted(-3, -3, 3, 3), 13, 13)  # keyboard focus only, as Windows does


class Card(QFrame):
    """A rounded panel of settings rows with a line between them, in the platform's colours."""

    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 2, 0, 2)
        layout.setSpacing(0)

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        line = QColor(self.palette().color(QPalette.ColorRole.WindowText))
        line.setAlphaF(0.12)
        p.setPen(QPen(line, 1))
        p.setBrush(self.palette().color(QPalette.ColorRole.Base))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)
        rows = [w for w in self.children() if isinstance(w, QWidget)]
        for w in rows[:-1]:
            y = w.geometry().bottom() + 1
            p.drawLine(QPointF(16, y), QPointF(self.width() - 16, y))


class SettingsDialog(QDialog):
    """Two panels of settings, saved as they change (changed() gets values())."""

    def __init__(self, settings, changed=lambda values: None):
        super().__init__()
        self.setWindowTitle("Settings - " + TITLE)
        self.setWindowIcon(QIcon(symbol("MIC", "#e00000", "white", 12)))
        self.changed = changed
        minutes = settings["ask_after_minutes"]
        self.frame, self.pulse, self.note = (Switch(checked=settings[key]) for key in ("frame", "frame_pulse", "note"))
        self.ask = Switch(checked=minutes is not None)
        self.px = QSpinBox(minimum=1, maximum=50, value=settings["frame_px"], suffix=" px")
        self.minutes = QSpinBox(minimum=1, maximum=24 * 60, value=minutes or 10, suffix=" minutes")  # 10: offered when it is switched on
        self.seconds = QSpinBox(minimum=5, maximum=600, value=settings["answer_seconds"], suffix=" seconds")
        self.alarm = Switch(checked=settings["alarm"])
        self.alarm.toggled.connect(lambda on: on and backend.play(alarm_sound()))  # let it be heard once
        self.alarm_minutes = QSpinBox(minimum=1, maximum=240, value=settings["alarm_minutes"], suffix=" minutes")
        self.read_seconds = QSpinBox(minimum=0, maximum=60, value=settings["screen_read_seconds"], suffix=" seconds",
                                     specialValueText="First read")
        for spin in (self.px, self.minutes, self.seconds, self.alarm_minutes, self.read_seconds):
            spin.setMinimumWidth(130)
        self.colours, swatches = {**COLOURS, **settings["frame_colours"]}, QWidget()
        row = QHBoxLayout(swatches)
        row.setContentsMargins(0, 0, 0, 0)
        for label, name in (("MIC", "Microphone"), ("CAM", "Webcam"), ("SCR", "Screen sharing"), ("M+C", "Several")):
            button = QToolButton(text=name, autoRaise=True, iconSize=QSize(36, 36),
                                 toolButtonStyle=Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            button.setToolTip(f"Change the colour for {name.lower()}")
            self.paint(button, label)
            button.clicked.connect(lambda checked=False, b=button, l=label: self.pick(b, l))
            row.addWidget(button)

        content = QWidget()  # scrolls when the screen is shorter than the window (a laptop at 150%); Close stays
        layout = QVBoxLayout(content)
        layout.setContentsMargins(24, 20, 24, 8)
        layout.setSpacing(8)
        layout.addWidget(text("While a device is in use", 2, bold=True))
        card = self.card(layout)
        self.row(card, "Frame around every monitor", "A coloured border along the edges of each screen.", self.frame)
        frame_rows = [self.row(card, "Thickness", "", self.px, indent=True),
                      self.row(card, "Pulse", "The frame fades in and out every 2 seconds.", self.pulse, indent=True)]
        self.row(card, "Message above every window", "Names the device and the program, at the top of each screen.", self.note)
        self.row(card, "Colours", "Click one to change it.", swatches)
        self.row(card, "Alarm", "A short sound every few minutes, as long as something is in use.", self.alarm)
        alarm_rows = [self.row(card, "Every", "Counted from when a device comes into use.", self.alarm_minutes,
                               indent=True)]
        layout.addSpacing(12)
        layout.addWidget(text("Automatic turn-off", 2, bold=True))
        card = self.card(layout)
        self.row(card, "Ask whether I am still using them",
                 "After a stretch of continuous use of the microphone, the webcam or screen sharing. "
                 "If you do not answer Yes in time, everything turns off.", self.ask)
        ask_rows = [self.row(card, "Ask after", "Continuous use before the question.", self.minutes, indent=True),
                    self.row(card, "Answer within", "Time to answer Yes before everything turns off.", self.seconds, indent=True)]
        layout.addWidget(text("Turning off mutes every microphone (programs keep running and record silence) and closes "
                              "the programs that use the webcam or share the screen, and any program that turns them on "
                              "again, until you choose \"Reconnect microphone, webcam and screen\" in the menu.",
                              -1, secondary=True))
        layout.addSpacing(12)
        layout.addWidget(text("Detection", 2, bold=True))
        card = self.card(layout)
        self.row(card, "Screen reads count after",
                 "Programs that copy the screen piece by piece (GDI on Windows, X11 or screencopy on Linux) count as "
                 "sharing it once they keep reading this long. Thunderbird and Firefox read it once whenever they open "
                 "a page; a screenshot is a single read.",
                 self.read_seconds)
        if sys.platform == "win32":  # GDI reads need Performance Log Users (or administrator rights)
            self.gdi_light, self.gdi_text, self.join = QLabel(), text("", -1, secondary=True), QPushButton("Join the group")
            control = QWidget()
            line = QHBoxLayout(control)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(self.gdi_light)
            line.addWidget(self.join)
            self.row(card, "Programs that copy the screen with GDI", self.gdi_text, control)
            self.join.clicked.connect(self.join_group)
            self.show_gdi()
        scroll = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame,
                             horizontalScrollBarPolicy=Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        footer, close = QHBoxLayout(), QPushButton("Close", default=True)
        footer.setContentsMargins(24, 12, 24, 20)
        close.clicked.connect(self.accept)
        footer.addWidget(text("Changes are saved as you make them.", -1, secondary=True), 1)
        footer.addWidget(close)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(scroll)
        outer.addLayout(footer)

        for switch, rows in ((self.frame, frame_rows), (self.ask, ask_rows), (self.alarm, alarm_rows)):
            for w in rows:
                switch.toggled.connect(w.setEnabled)
                w.setEnabled(switch.isChecked())
        for signal in (self.frame.toggled, self.pulse.toggled, self.note.toggled, self.ask.toggled, self.alarm.toggled,
                       self.px.valueChanged, self.minutes.valueChanged, self.seconds.valueChanged,
                       self.alarm_minutes.valueChanged, self.read_seconds.valueChanged):
            signal.connect(lambda *_: self.changed(self.values()))
        self.setMinimumWidth(640)
        # the wrapped texts' height at the real width (adjustSize() would take a narrower one), within the screen
        tall = content.heightForWidth(640) + footer.sizeHint().height()
        self.resize(640, min(tall, QGuiApplication.primaryScreen().availableGeometry().height() - 60))

    @staticmethod
    def card(layout):
        card = Card()
        layout.addWidget(card)
        return card

    @staticmethod
    def row(card, title, description, control, indent=False):
        """A row of the card: its title and description on the left, the control on the right."""
        row, words = QWidget(), QVBoxLayout()
        line = QHBoxLayout(row)
        line.setContentsMargins(44 if indent else 16, 10, 16, 10)
        line.setSpacing(16)
        words.setSpacing(2)
        words.addWidget(text(title))
        if description:  # a text, or a label to change later
            words.addWidget(description if isinstance(description, QLabel) else text(description, -1, secondary=True))
        line.addLayout(words, 1)
        line.setAlignment(words, Qt.AlignmentFlag.AlignVCenter)  # title and description stay together
        line.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        control.setAccessibleName(title)
        card.layout().addWidget(row)
        return row

    def show_gdi(self):
        light, words, offer = gdi_state(backend.in_group(backend.PERF_LOG_USERS), backend.in_group(backend.ADMINISTRATORS),
                                        backend.JOINED, backend.WARNING)
        self.gdi_light.setText(light)
        self.gdi_text.setText(words)
        self.join.setVisible(offer)

    def join_group(self):
        """Windows' administrator prompt, in a thread of its own: the light keeps going while it waits."""
        self.join.setEnabled(False)
        backend.JOINED = None
        worker = threading.Thread(target=backend.join_perf_log_users, args=(int(self.winId()),), daemon=True)
        worker.start()
        wait = QTimer(self, interval=300)

        def done():
            if not worker.is_alive():
                wait.stop()
                self.join.setEnabled(True)
                self.show_gdi()
        wait.timeout.connect(done)
        wait.start()

    def paint(self, button, label):
        colour = QColor(self.colours[label])
        button.setIcon(QIcon(symbol(label, colour.name(), "black" if colour.lightness() > 140 else "white", 14)))

    def pick(self, button, label):
        colour = QColorDialog.getColor(QColor(self.colours[label]), self, f"Colour for {button.text().lower()}")
        if colour.isValid():
            self.colours[label] = colour.name()
            self.paint(button, label)
            self.changed(self.values())

    def values(self):
        return {"ask_after_minutes": self.minutes.value() if self.ask.isChecked() else None,
                "answer_seconds": self.seconds.value(), "frame": self.frame.isChecked(), "frame_px": self.px.value(),
                "frame_pulse": self.pulse.isChecked(), "frame_colours": self.colours, "note": self.note.isChecked(),
                "alarm": self.alarm.isChecked(), "alarm_minutes": self.alarm_minutes.value(),
                "screen_read_seconds": self.read_seconds.value()}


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
        layout.addWidget(QLabel(f"The microphone, the webcam or screen sharing has been in use for {minutes} minute{'s' if minutes != 1 else ''}.\n"
                                "Are you still using them?"))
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
        self.next_alarm = None
        self.reads = {}      # screen reads (GDI, X11) -> since when, monotonic
        self.tick, self.shown, self.last_error, self.dialog = 0, None, None, None
        self.tray = QSystemTrayIcon(self.icons["idle"])
        self.tray.setToolTip(TITLE)  # the first tooltip also finds our entry in NotifyIconSettings (Windows)
        menu = QMenu()
        menu.addAction("Settings...", self.show_settings)
        self.reconnect_action = menu.addAction("Reconnect microphone, webcam and screen", self.reconnect)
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
        current = steady(self.reads, SNAPSHOT["sessions"], time.monotonic(), self.settings["screen_read_seconds"])
        if rows := update(self.open, current, now, backend.program):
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
        if cut.keys() & {"webcam", "screen"} and (notes := self.close_users()):
            self.tray.showMessage(TITLE, "\n".join(notes) + "\nMenu: Reconnect microphone, webcam and screen.")
        live = kinds - cut.keys()
        top = next((kind for kind in ("screen", "webcam", "microphone") if kind in live), None)  # one in the tray
        programs = {}
        for (kind, _, _), (_, program) in self.open.items():
            if kind in live:
                programs.setdefault(Path(program).name, set()).add(kind)
        using = tuple((name, tuple(k for k in DEVICES if k in kinds_)) for name, kinds_ in sorted(programs.items()))
        tip = "; ".join(f"{name}: {', '.join(DEVICES[k] for k in kinds_)}" for name, kinds_ in using)
        if cut:
            tip = f"Disconnected: {', '.join(DEVICES[k] for k in cut)} (menu: Reconnect)" + ("; " + tip if tip else "")
        if top:
            self.tray.setIcon(self.icons[LABELS[top], self.tick % 2])
        elif (state := "off" if cut else "idle") != self.shown:
            self.tray.setIcon(self.icons[state])
        self.shown = "on" if top else "off" if cut else "idle"
        if (tip := tip[:120] or TITLE) != self.tray.toolTip():  # Windows caps tray tooltips at 127 characters
            self.tray.setToolTip(tip)
        s = self.settings
        colours = {**COLOURS, **s["frame_colours"]}
        colour = (colours[LABELS[top]] if len(live) == 1 else colours["M+C"]) if top else None
        self.frame.show(colour if s["frame"] or s["note"] else None, s["frame_px"],
                        s["frame_pulse"], s["frame"], using if top and s["note"] else None)
        ring, self.next_alarm = alarm_due(self.next_alarm, bool(top) and s["alarm"], now, s["alarm_minutes"])
        if ring:
            backend.play(alarm_sound())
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
        cut["webcam"] = cut["screen"] = True  # step() also closes the programs that turn them on later
        save_settings(self.settings)
        notes = self.close_users()  # before any message: an unanswered notification can block for 25 s on Linux
        self.tray.showMessage(TITLE, "Turned off: microphones muted, programs using the webcam or sharing the screen closed.\n"
                              + "".join(note + "\n" for note in notes)
                              + "To turn them on again: menu, Reconnect microphone, webcam and screen.")

    def close_users(self):
        """Close every program that uses a webcam or captures the screen while that device is cut, and those
        recording past the microphones' mute (straight from the sound card on Linux); one line each."""
        notes, cut = [], self.settings["cut"]
        for kind, device, pid in list(self.open):
            if pid == os.getpid() or pid in self.closed or kind not in cut:
                continue
            if kind != "microphone" or pid and backend.bypasses_mute(pid):
                self.closed.add(pid)
                why = backend.close_program(pid) if pid else "its program is unknown: elevated, or another user's"
                program = Path(self.open[kind, device, pid][1]).name
                notes.append(f"{DEVICES[kind]} disconnected: {program} " + (f"not closed ({why})." if why else "closed."))
        return notes

    def reconnect(self):
        cut = self.settings["cut"]
        if isinstance(cut.get("microphone"), list):
            backend.unmute_microphones(cut["microphone"])
        self.settings["cut"], self.closed = {}, set()
        save_settings(self.settings)
        self.since = None  # the count starts again

    def show_settings(self):
        """Not modal: a question that comes up meanwhile must stay clickable."""
        if not self.dialog:
            self.dialog = SettingsDialog(self.settings, self.apply_settings)
            # dropped after the signal: deleting the window inside its own signal would crash
            self.dialog.finished.connect(lambda: QTimer.singleShot(0, lambda: setattr(self, "dialog", None)))
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()

    def apply_settings(self, values):
        self.settings.update(values)
        save_settings(self.settings)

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
               {"source": 2, "corked": True, "properties": {"application.process.id": "125"}},  # paused
               {"source": 2, "corked": False, "properties": {"application.process.id": "126", "stream.monitor": "true"}},
               {"source": 2, "corked": False, "properties": {"application.process.id": "127",  # a meter on PulseAudio
                                                              "application.id": "org.PulseAudio.pavucontrol"}}]
    assert backend_linux.mic_streams(sources, outputs) == {("microphone", "USB Camera Mic", 123)}
    direct = [{"source": 2, "client": "7", "corked": False, "properties": {}}]  # pw-record: the pid is on its client
    assert backend_linux.mic_streams(sources, direct, [{"index": 7, "properties": {"application.process.id": "321"}}]) \
        == {("microphone", "USB Camera Mic", 321)}
    node = lambda i, name, cls, client=None, **more: {"id": i, "type": "PipeWire:Interface:Node", "info": {"props": {
        "node.name": name, "media.class": cls, "client.id": client, **more}}}
    link = lambda i, out, inp, state="active": {"id": i, "type": "PipeWire:Interface:Link",
                                                "info": {"output-node-id": out, "input-node-id": inp, "state": state}}
    client = lambda i, pid, **more: {"id": i, "type": "PipeWire:Interface:Client",
                                     "info": {"props": {"pipewire.sec.pid": pid, **more}}}
    cast = "Stream/Output/Video"  # as KWin 6.8 (node.name kwin_wayland) and Mutter 51 (gnome-shell) publish screencasts
    dump = [node(50, "kwin_wayland", cast), node(60, "webrtc-consume-stream", "Stream/Input/Video", 70), client(70, 4321),
            link(80, 50, 60), node(51, "kwin_wayland", cast), node(61, "thumb", "Stream/Input/Video", 71), client(71, 99),
            link(81, 51, 61)]
    comm = {4321: "firefox", 99: "plasmashell", 555: "gst-launch-1.0", 1608: "xdg-desktop-por", 2: "kthreadd",
            700: "firefox", 701: "firefox", 3069: "parecord", 3071: "pw-record", 1225: "pipewire"}.get
    assert backend_linux.pw_streams(dump, comm) == {("screen", "Screen capture", 4321)}  # not plasmashell's thumbnail
    assert backend_linux.pw_streams(dump[:1], comm) == set()  # a stream nobody reads
    assert backend_linux.pw_streams([*dump[:3], link(80, 50, 60, "paused")], comm) == set()  # no frames flow
    gnome = [node(84, "gnome-shell", cast), node(85, "camtest", "Stream/Input/Unknown", 86), client(86, 555), link(87, 84, 85)]
    assert backend_linux.pw_streams(gnome, comm) == {("screen", "Screen capture", 555)}
    portal = lambda app_pid, binary, **more: [*gnome[:2], client(86, 1608, **{  # through the portal, as Mutter 51 showed it
        "pipewire.access": "portal", "application.process.id": app_pid, "application.process.binary": binary, **more}),
        gnome[3]]
    assert backend_linux.pw_streams(portal(555, "gst-launch-1.0"), comm) == {("screen", "Screen capture", 555)}
    assert backend_linux.pw_streams(portal(2, "firefox"), comm, lambda: [2, 701, 700]) \
        == {("screen", "Screen capture", 1608)}  # a sandbox's PID 2, no app ID: the portal, not any firefox
    flatpak = {"pipewire.access.portal.app_id": "org.mozilla.firefox"}  # as for GNOME Snapshot 51 from Flathub
    found = {}
    assert backend_linux.pw_streams(portal(2, "firefox", **flatpak), comm, lambda: [2, 701, 700],
                                    {701: "org.mozilla.firefox"}.get, found) == {("screen", "Screen capture", 701)}  # not 700
    assert backend_linux.pw_streams(portal(2, "firefox", **flatpak), comm, lambda: [2, 700], {}.get, found) \
        == {("screen", "Screen capture", 701)}  # the app ended a moment before its client: still the app's
    assert backend_linux.pw_streams(gnome[:1], comm, found=found) == set() and not found  # the client went: forgotten
    assert backend_linux.pw_streams(portal(2, "firefox", **flatpak), comm, lambda: [2, 700], {}.get, found) \
        == {("screen", "Screen capture", 1608)}  # no process in the app: the portal, never a same-named stranger
    assert backend_linux.pw_streams(portal(2, "zoom"), comm, lambda: [2, 700]) \
        == {("screen", "Screen capture", 1608)}  # not found: the portal, for an unknown program
    assert backend_linux.pw_streams([*gnome[:2], client(86, 1608), gnome[3]], comm) == set()  # KDE's dialog preview
    camera = [node(81, "v4l2_input.platform-vivid.0", "Video/Source", **{"object.path": "v4l2:/dev/video-none",
                                                                          "media.role": "Camera"}),
              node(90, "pwcons", "Stream/Input/Unknown", 86), client(86, 555), link(91, 81, 90)]
    assert backend_linux.pw_streams(camera, comm) == {("webcam", "/dev/video-none", 555)}  # no sysfs name: the device
    reads = lambda i, cl, state="active", **more: [node(i, "rec", "Stream/Input/Audio", cl, **more), link(i + 1, 63, i, state)]
    pulse = lambda i, pid: client(i, 1472, **{"client.api": "pipewire-pulse", "application.process.id": pid})  # 1472: pipewire-pulse
    audio = [node(63, "vmic", "Audio/Source", **{"node.description": "VirtualMic"}),
             *reads(78, 76), pulse(76, 3069), *reads(82, 77), client(77, 3071),  # parecord, pw-record
             *reads(94, 92, **{"stream.monitor": True}), pulse(92, 3061),  # pavucontrol's level meter
             *reads(67, 54), client(54, 1225), *reads(100, 102, "paused"), pulse(102, 3080)]  # PipeWire's loopback; corked
    assert backend_linux.pw_streams(audio, comm) == {("microphone", "VirtualMic", 3069), ("microphone", "VirtualMic", 3071)}
    easy = [audio[0], node(85, "easyeffects_source", "Audio/Source/Virtual", **{  # as EasyEffects 8.2 builds it
                "node.description": "Easy Effects Source", "node.group": "ee_source_group"}),
            node(89, "ee_sie_spectrum", None, 120, **{"node.group": "ee_source_group"}), client(120, 3180),
            link(90, 63, 89), node(134, "parecord", "Stream/Input/Audio", 76), pulse(76, 3069), link(135, 85, 134)]
    assert backend_linux.pw_streams(easy, comm) == {("microphone", "Easy Effects Source", 3069)}  # not EasyEffects
    casts = {}  # niri 26.04's event stream, as wayvnc with a VNC client connected showed it
    wayvnc = {"stream_id": 1, "session_id": 1, "kind": "WlrScreencopy", "target": {"Output": {"name": "winit"}},
              "is_dynamic_target": False, "is_active": True, "pid": 3125, "pw_node_id": None}
    for event in [{"Ok": "Handled"}, {"CastsChanged": {"casts": []}}, {"CastStartedOrChanged": {"cast": wayvnc}},
                  {"CastStartedOrChanged": {"cast": {**wayvnc, "stream_id": 2, "kind": "PipeWire", "pid": None}}}]:
        backend_linux.niri_update(casts, event)
    assert backend_linux.wm_screens(casts, {}, set()) == {("screen", "Screencopy", 3125)}  # PipeWire's: from the graph
    backend_linux.niri_update(casts, {"CastStopped": {"stream_id": 1}})
    assert backend_linux.wm_screens(casts, {}, set()) == set()
    with tempfile.TemporaryDirectory() as d:  # wlr-screencopy's code, in a program or a library
        for name, data in (("grim", b"\0zwlr_screencopy_manager_v1\0"), ("foot", b"\0wl_shm\0"), ("empty", b"")):
            Path(d, name).write_bytes(data)
        assert backend_linux.carries(Path(d, "grim")) and not backend_linux.carries(Path(d, "foot"))
        assert not backend_linux.carries(Path(d, "empty")) and not backend_linux.carries(Path(d, "gone"))
    tcp = {"10": "0A", "20": "0A", "21": "01", "30": "01"}  # wayvnc waiting, wayvnc serving, a client
    assert backend_linux.serving(set(), tcp) and backend_linux.serving({"30"}, tcp)
    assert not backend_linux.serving({"10", "99"}, tcp) and backend_linux.serving({"20", "21"}, tcp)
    shares = {}  # Hyprland 0.57's event socket, as grim, wf-recorder and wayvnc showed it
    for line in ["screencast>>1,monitor", "screencastv2>>1,monitor,Virtual-1", "screencastv2>>1,region,Virtual-1",
                 "screencastv2>>1,region,Virtual-1", "screencastv2>>0,region,Virtual-1", "workspace>>2"]:
        backend_linux.hypr_update(shares, line)
    assert shares == {("monitor", "Virtual-1"): 1, ("region", "Virtual-1"): 1}
    assert backend_linux.wm_screens({}, shares, set()) == {("screen", "Screencopy", 0)}  # Hyprland names no program
    assert backend_linux.wm_screens({}, shares, {("screen", "Screen capture", 4321)}) == set()  # the portal's
    for line in ["screencastv2>>0,monitor,Virtual-1", "screencastv2>>0,region,Virtual-1", "screencastv2>>0,window,x"]:
        backend_linux.hypr_update(shares, line)
    assert shares == {}  # the last stop belongs to a session opened before we listened
    objs = {}  # pw-dump --monitor: the whole graph, then what changed or went away
    backend_linux.graph_update(objs, [*dump[:4], {"id": 40, "type": "PipeWire:Interface:Metadata", "metadata": []}])
    backend_linux.graph_update(objs, [link(80, 50, 60, "paused"), {"id": 70, "info": None}])
    assert sorted(objs) == [40, 50, 60, 80] and objs[80]["info"]["state"] == "paused"  # metadata has no info: kept
    with tempfile.TemporaryDirectory() as asound:  # /proc/asound, as with arecord -D hw:Loopback recording
        for pcm, text in [("pcm0c/sub0/status", "state: RUNNING\nowner_pid   : 2192\ntrigger_time: 125.9\n"),
                          ("pcm0c/info", "card: 0\nid: Loopback PCM\nname: Loopback PCM\n"),
                          ("pcm1c/sub0/status", "state: RUNNING\nowner_pid   : 1224\n"),  # PipeWire, for its clients
                          ("pcm2c/sub0/status", "closed\n")]:
            Path(asound, "card0", pcm).parent.mkdir(parents=True, exist_ok=True)
            Path(asound, "card0", pcm).write_text(text)
        assert backend_linux.alsa_streams(Path(asound), {2192: "arecord", 1224: "pipewire"}.get) \
            == {("microphone", "Loopback PCM", 2192)}
        assert backend_linux.bypasses_mute(2192, Path(asound), {2192: "arecord", 1224: "pipewire"}.get)  # closed at turn-off
        assert not backend_linux.bypasses_mute(1224, Path(asound), {2192: "arecord", 1224: "pipewire"}.get)
    mask, area, me = 0x1FFFFF, 1920 * 1080, 0x400000  # X11: client 0x400000 reads; root is 0x1d7
    get = lambda drawable, w, h, order="=": struct.pack(order + "BBHIhhHHI", 73, 2, 5, drawable, 0, 0, w, h, 0xFFFFFFFF)
    shm = lambda drawable, w, h: struct.pack("=BBHIhhHHIB3xII", 130, 4, 8, drawable, 0, 0, w, h, 0xFFFFFFFF, 2, 9, 0)
    copy = lambda src, w, h: struct.pack("=BxHIIIhhhhHH", 62, 7, src, me + 5, me + 6, 0, 0, 0, 0, w, h)
    capture = lambda data, swapped=False: backend_linux.x11_capture(data, me, mask, area, 130, swapped)
    assert capture(get(0x1D7, 1920, 1080)) and capture(shm(0x1D7, 1920, 1080)) and capture(copy(0x1D7, 1920, 1080))
    assert capture(get(0x600003, 1000, 600))  # another program's window, more than a quarter of the screen
    assert not capture(get(0x1D7, 16, 16))  # a colour picker's few pixels
    assert not capture(get(me + 5, 1920, 1080))  # its own window
    assert not capture(copy(0x600003, 1920, 1080))  # CopyArea counts only from the root window
    assert not backend_linux.x11_capture(shm(0x1D7, 1920, 1080), me, mask, area, None)  # no MIT-SHM on this server
    assert capture(get(0x1D7, 1920, 1080, "<" if sys.byteorder == "big" else ">"), swapped=True)
    seen = {me: (10.0, 4321), 0x600000: (11.5, os.getpid()), 0x800000: (7.0, 55)}  # (last read, PID)
    assert backend_linux.x11_readers(seen, 11.9) == {("screen", "X11", 4321)}  # not this very process, nor 55
    assert backend_linux.x11_readers(seen, 12.5) == set()  # 2 seconds after the last read
    assert backend.program(os.getpid()) != f"PID {os.getpid()}"
    if sys.platform == "win32":  # a GDI read: the Type our own read logged; seen for GDI_SECONDS after the latest
        assert backend.gdi_read(0x80000007, 0x80000007) and not backend.gdi_read(0x80000007, None)
        assert not backend.gdi_read(0x7, 0x80000007)
        assert backend.gdi_readers({1: 100.0, 2: 90.0}, 100.0 + backend.GDI_SECONDS - 0.5) == {1}
        assert isinstance(backend.in_group(backend.PERF_LOG_USERS), bool) and backend.user_sid().startswith("S-1-5-")
        member, added, refused, admin = (gdi_state(*a) for a in ((True, False, None, None), (False, False, 0, None),
                                                                    (False, False, 1223, None), (False, True, None, None)))
        assert "In the group" in member[0] and not member[2] and "Added" in added[0] and not added[2]
        assert refused[2] and refused[1].startswith("You refused") and "runs as administrator" in admin[1] and admin[2]
        assert gdi_state(True, False, None, "refused (error 8)")[1] == "refused (error 8)"  # the session's own error
    first, mic, read = {}, ("microphone", "Mic", 1), ("screen", "GDI", 2)
    assert steady(first, {mic, read}, 10.0, 3) == {mic}  # a screen read counts only once it keeps going...
    assert steady(first, {mic, read}, 12.9, 3) == {mic}
    assert steady(first, {mic, read}, 13.0, 3) == {mic, read}  # ...for 3 seconds in a row
    assert steady(first, {mic}, 14.0, 3) == {mic} and not first  # it stopped: the count starts again
    assert steady(first, {read}, 15.0, 0) == {read}  # 0: from the first read
    app = QApplication.instance() or QApplication([])
    five = datetime.timedelta(minutes=5)
    assert alarm_due(None, True, t0, 5) == (False, t0 + five)  # the first one after N minutes
    assert alarm_due(t0 + five, True, t1 - datetime.timedelta(seconds=1), 5) == (False, t0 + five)
    assert alarm_due(t0 + five, True, t1, 5) == (True, t1 + five)
    assert alarm_due(t0 + five, False, t1, 5) == (False, None)  # nothing in use, or the alarm off
    with wave.open(str(alarm_sound())) as f:
        assert f.getnframes() == round(1.2 * f.getframerate())
    custom = {**DEFAULTS, "ask_after_minutes": 25, "frame": False, "frame_px": 12, "frame_pulse": False,
              "alarm": True, "alarm_minutes": 3, "screen_read_seconds": 0,
              "frame_colours": {**COLOURS, "CAM": "#00ff00"}, "note": False}
    for settings in (DEFAULTS, custom):  # the settings window gives back what it was given
        assert {**settings, **SettingsDialog(settings).values()} == settings
    seen = []
    dialog = SettingsDialog(DEFAULTS, seen.append)
    assert not dialog.minutes.parentWidget().isEnabled()  # the question is off by default
    dialog.ask.click()  # a switch saves at once and enables the rows that depend on it
    assert seen[-1]["ask_after_minutes"] == 10 and dialog.minutes.parentWidget().isEnabled()
    dialog.ask.click()
    assert seen[-1]["ask_after_minutes"] is None and not dialog.minutes.parentWidget().isEnabled()
    reader = threading.Thread(target=poll, daemon=True)  # as in the light: a thread of its own
    reader.start()
    time.sleep(2)
    assert SNAPSHOT["error"] is None, SNAPSHOT["error"]
    print(f"selftest ok; in use now: {set(SNAPSHOT['sessions']) or 'nothing'}")
    if warning := getattr(backend, "WARNING", None):
        print(warning)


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
