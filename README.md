# cam_mic_tray

A taskbar light that tells you, in a way you cannot miss, when a program is using your
microphone or your webcam. It also keeps a log of every session, and asks you after a while
whether you are still using them, turning them off if you do not answer.

Windows 11 and Linux (KDE Plasma). One Python script, run with [uv](https://docs.astral.sh/uv/),
no installer and no administrator rights.

![A monitor while a program records from the microphone: a red frame around the screen and the message "In use - Microphone: ffmpeg.exe" at the top](docs/screenshot.jpg)

## What it does

- **Light in the notification area**, always visible on the taskbar (not hidden behind the
  overflow arrow on Windows):

  | Icon | Meaning |
  | --- | --- |
  | grey dot | nothing in use |
  | square blinking red/yellow with a microphone, a camera or both | microphone, webcam or both in use; hover it to see which programs |
  | black `OFF` | microphone and webcam turned off by the light (see below) |
  | magenta `!` | the devices cannot be read; the error is in `errors.log` |

- **Frame around every monitor** while a device is in use: a thick line around each screen,
  red for the microphone, blue for the webcam, magenta for both, that slowly pulses.
- **Message above every window**, at the top of each screen: "In use - Microphone:
  app.exe", in the same colour.
- Clicks go through the frame and the message. In the settings you can hide either of them,
  and change the frame's thickness and pulse and the three colours.
- **Log**: one row per session in `cam_mic_log.csv`, with start, stop, seconds, device type,
  device name and the program's path.
- **Question after N minutes**: after N minutes of continuous use of the microphone or the
  webcam, a window on top of the others asks "Are you still using them?" with a countdown.
  It does not take the keyboard, so a key typed elsewhere cannot answer it.
  - "Yes, I am using them" starts the N minutes again.
  - "No, turn everything off", closing the window, or no answer within X seconds turns
    everything off: every microphone is muted (programs keep running and record silence) and
    the program streaming from the webcam is closed, as is any program that turns it on
    later, until you choose "Reconnect microphone and webcam" in the menu.
  - Settings (left click on the icon, or menu "Settings..."): N minutes (default 10) or
    never, X seconds (default 30).

Menu: "Settings...", "Reconnect microphone and webcam", "Open log", "Quit". Quitting, and the
next start after a crash, also reconnect.

## Why another one

- On Windows 11, most tools of this kind read the registry's
  `CapabilityAccessManager\ConsentStore\{microphone,webcam}` keys. Since the cumulative
  updates of October 2026 Windows no longer updates them on more and more PCs (reported on
  builds 26200 and 26300, rolled out gradually; see
  [thewh1teagle/vibe#1701](https://github.com/thewh1teagle/vibe/issues/1701) and
  [HASS.Agent.NET10#94](https://github.com/v1k70rk4/HASS.Agent.NET10/pull/94)), and there
  those tools see nothing. This one asks the audio engine and Media Foundation directly.
- Windows' own indicator is a small icon, and on some PCs it shows nothing for the webcam.
- KDE Plasma's camera indicator sees only programs that use the camera through PipeWire, not
  those that open `/dev/video*` directly ([KDE bug 482614](https://bugs.kde.org/show_bug.cgi?id=482614)).
- None of the tools we found keeps a session log, asks after N minutes and turns the devices
  off, on both Windows and Linux.

## Requirements

- [uv](https://docs.astral.sh/uv/getting-started/installation/). It installs Python and the
  dependencies (PySide6; on Windows also pycaw and comtypes) the first time.
- Windows 11.
- Linux with PipeWire or PulseAudio and a tray that shows StatusNotifierItem icons (KDE
  Plasma does). On Fedora: `sudo dnf install pulseaudio-utils xcb-util-cursor` (`pactl`, and
  the library Qt's X11 backend needs). **The Linux part has not been tested on a Linux desktop
  yet.**

## Run

    uv run --script cam_mic_tray.py

On Windows, without a console window:

    uvw run -q --gui-script cam_mic_tray.py

Self-test (checks the logic and reads the devices once):

    uv run --script cam_mic_tray.py --selftest

## Start at login

- **Windows**: press Win+R, type `shell:startup`, and create there a shortcut with target
  `uvw.exe run -q --gui-script "C:\path\to\cam_mic_tray\cam_mic_tray.py"` (`uvw.exe` is next
  to `uv.exe`, usually in `%USERPROFILE%\.local\bin`).
- **Linux**: create `~/.config/autostart/cam_mic_tray.desktop`:

      [Desktop Entry]
      Type=Application
      Name=cam_mic_tray
      Exec=uv run --script /path/to/cam_mic_tray/cam_mic_tray.py

## Files

In `%LOCALAPPDATA%\cam_mic_tray` on Windows, in `~/.local/state/cam_mic_tray` on Linux:

| File | Content |
| --- | --- |
| `cam_mic_log.csv` | one row per session: `start`, `stop`, `seconds`, `type` (Microphone or Webcam), `device`, `program` |
| `settings.json` | N minutes, X seconds, the frame's settings, and what "Reconnect" must undo |
| `errors.log` | errors, with their traceback |

## How it works

| | Windows (`backend_windows.py`) | Linux (`backend_linux.py`) |
| --- | --- | --- |
| microphone in use | WASAPI audio sessions in the Active state on every capture device | PipeWire/PulseAudio recording streams (`pactl -f json list source-outputs`), monitor sources and paused streams excluded |
| webcam in use | Media Foundation's sensor activity monitor (`MFCreateSensorActivityMonitor`) | processes holding `/dev/video*` open (`/proc/<pid>/fd`) |
| microphone off | mute every capture device | `pactl set-source-mute` on every microphone |
| webcam off | end the process (TerminateProcess) | SIGTERM to the process |

The devices are read twice a second, in a thread of their own; the interface is Qt (PySide6).

## Limits

- Closing the webcam's program is abrupt on Windows: what is not saved in that program is lost.
- The webcam's privacy switch cannot be used instead: set through the registry, it neither
  stopped a running stream nor blocked a new one in our tests.
- A session shorter than half a second can be missed. Sessions still open when the computer
  shuts down are not logged.
- On Linux, a program that uses the camera through the PipeWire portal (Flatpak apps) shows up
  as `pipewire`, and is not closed: that would cut every program's sound.
- On Windows, Media Foundation may not see every camera driver or virtual camera.

## License

MIT, see [LICENSE](LICENSE).
