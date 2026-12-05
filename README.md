# cam_mic_tray

A taskbar light that tells you, in a way you cannot miss, when a program is using your
microphone or your webcam, or sharing your screen. It also keeps a log of every session, and
asks you after a while whether you are still using them, turning them off if you do not answer.

Windows 11 and Linux (tested on KDE Plasma, GNOME, sway, labwc, river, niri and Hyprland). One Python script, run with [uv](https://docs.astral.sh/uv/),
no installer and no administrator rights.

![A monitor during a video call: a magenta frame around the screen and, at the top, the message "In use", then a microphone icon and chrome.exe, then the microphone, webcam and screen icons and ms-teams.exe](docs/screenshot.jpg)

Not every way of capturing the screen can be seen: [What it sees](#what-it-sees) says which are.

## What it does

- **Light in the notification area**, always visible on the taskbar (not hidden behind the
  overflow arrow on Windows):

  | Icon | Meaning |
  | --- | --- |
  | grey dot | nothing in use |
  | square blinking red/yellow with a screen, a camera or a microphone | something in use: the first of screen sharing, webcam and microphone that is; hover it to see every device and program |
  | black `OFF` | devices turned off by the light (see below) |
  | magenta `!` | the devices cannot be read; the error is in `errors.log` |

- **Frame around every monitor** while a device is in use: a thick line around each screen,
  red for the microphone, blue for the webcam, orange for screen sharing, magenta for several
  at once, that slowly pulses.
- **Message above every window**, at the top of each screen, in the same colour: "In use",
  then each program after the icons of the devices it uses. The tray icon's tooltip lists them
  the same way: "ms-teams.exe: Microphone, Webcam, Screen".
- Clicks go through the frame and the message. In the settings you can hide either of them,
  and change the frame's thickness and pulse and the four colours. Changes apply as you make
  them.
- **Alarm** (off by default): a short sound every N minutes (default 5) as long as something
  is in use.
- **Log**: one row per session in `cam_mic_log.csv`, with start, stop, seconds, device type,
  device name and the program's path.
- **Question after N minutes** (off by default): after N minutes of continuous use of the microphone, the
  webcam or screen sharing, a window on top of the others asks "Are you still using them?"
  with a countdown. It does not take the keyboard, so a key typed elsewhere cannot answer it.
  - "Yes, I am using them" starts the N minutes again.
  - "No, turn everything off", closing the window, or no answer within X seconds turns
    everything off: every microphone is muted (programs keep running and record silence), and
    the programs using the webcam or sharing the screen are closed (on Linux, also those
    recording straight from the sound card, which the mute does not reach), as is any program
    that turns them on later, until you choose "Reconnect microphone, webcam and screen" in the
    menu.
  - Settings (left click on the icon, or menu "Settings..."): switch it on, then N minutes
    (10 suggested) and X seconds (default 30). It is off by default because it closes the
    program of a video call that lasts longer than N minutes, unless you answer "Yes".

Menu: "Settings...", "Reconnect microphone, webcam and screen", "Open log", "Quit". Quitting,
and the next start after a crash, also reconnect.

## What it sees

✅ seen, ❌ not seen, ❓ not tested. How each is read: [How it works](#how-it-works); the gaps:
[What it cannot see](#what-it-cannot-see).

| | Microphone | Webcam | Screen sharing |
| --- | --- | --- | --- |
| **Windows 11** | ✅ any program recording through Windows' audio engine (WASAPI, and the APIs built on it: DirectShow, Media Foundation, WinMM)<br>❓ ASIO drivers, which bypass the audio engine | ✅ any program using a camera through Media Foundation or DirectShow<br>❓ virtual cameras and some drivers | ✅ Windows.Graphics.Capture<br>✅ Desktop Duplication (DXGI)<br>✅ GDI reads of the screen (BitBlt, PrintWindow) with the account in Performance Log Users, or the light run as administrator; ❌ otherwise<br>❌ GDI reads of a window's own image (OBS's window capture, BitBlt method)<br>✅ a capture by a program run as administrator or by another user, without its name |
| **Linux, Wayland** | ✅ through PipeWire<br>✅ through PulseAudio<br>✅ straight from the sound card (ALSA)<br>(level meters do not count) | ✅ `/dev/video*` opened directly<br>✅ through PipeWire (the camera portal: Flatpak apps) | ✅ through PipeWire, on any desktop: the portal's screen casts (browsers, OBS, video calls)<br>✅ wlr-screencopy (`grim`, `wf-recorder`, `wayvnc`, `wl-mirror`) on sway, labwc, river, niri and Hyprland: a program that carries its code counts while it runs<br>❓ a program that captures only through the newer ext-image-copy-capture |
| **Linux, X11** | as on Wayland | as on Wayland | ✅ GetImage, MIT-SHM and CopyArea of a quarter of the screen or more<br>❌ Composite or OpenGL capture (OBS's window capture), a browser sharing one window<br>❌ an X server without the RECORD extension |
| **macOS** | ❌ not supported | ❌ not supported | ❌ not supported |

Screen reads (GDI, X11, screencopy) count once they last 3 seconds, so a single screenshot does
not light the tray (setting "Screen reads count after").

### Programs tested

| System | Program | Microphone | Webcam | Screen sharing |
| --- | --- | --- | --- | --- |
| Windows 11 (build 26300) | Microsoft Teams | ✅ | ✅ | ✅ Desktop Duplication |
| | Chrome 158 and Edge 158, sharing the screen or a window (as Meet, Discord and Zoom do in a browser) | | | ✅ Windows.Graphics.Capture; Chrome's share picker reads the screen for its thumbnails, so the light comes on as soon as it opens |
| | Firefox 159, sharing the screen | | | ✅ Desktop Duplication |
| | OBS 33: Display Capture (DXGI and Windows 10 methods), Window Capture (Windows 10 method) | | | ✅ Desktop Duplication, Windows.Graphics.Capture |
| | OBS 33: Window Capture, BitBlt method | | | ❌ |
| | ffmpeg: `dshow`, `gfxcapture`, `ddagrab`, `gdigrab` | ✅ | ✅ | ✅ Windows.Graphics.Capture, Desktop Duplication, GDI |
| | .NET `CopyFromScreen` | | | ✅ GDI |
| | Thunderbird and Firefox opening a page | | | a single GDI read: not counted, as intended |
| | Zoom Workplace 7.1.9, in Zoom's test meeting (which does not allow sharing) | ✅ | ✅ | ❓ |
| | AnyDesk 9.8.5 (not installed), an incoming session accepted without administrator rights | | | ✅ Desktop Duplication, and GDI for a moment when it switches monitor |
| Fedora 45, KDE Plasma 6.8.4 (Wayland) | `parecord` and `pw-record` (a paused recording does not count) | ✅ | | |
| | `arecord` straight from a sound card (ALSA) | ✅ | | |
| | EasyEffects' microphone, with a program recording from it | ✅ the program | | |
| | pavucontrol's level meters | not counted, as intended | | |
| | `ffmpeg` on a webcam (`/dev/video0`); a GStreamer program on it through PipeWire | | ✅ | |
| | a screen cast through the portal (GStreamer) | | | ✅ |
| | the taskbar's window thumbnails | | | not counted, as intended |
| Fedora 45, GNOME 51 | the programs above, and the level meter of GNOME's sound settings (not counted) | ✅ | ✅ | ✅ |
| | GNOME Snapshot from Flathub | | ✅ | |
| Fedora 45, sway 1.12, labwc 0.20.2, river 0.5.1, niri 26.04 (nested in GNOME) | `wayvnc` with a VNC client connected | | | ✅ |
| | `wf-recorder`, also started by a shell's `exec`; `wl-mirror` (not on niri, where they do not start in the VM) | | | ✅ |
| | `wayvnc` with no client connected; a terminal (`foot`) | | | not counted, as intended |
| | `grim` (one screenshot) | | | not counted, as intended |
| Fedora 45, Hyprland 0.57 | `wayvnc` with a VNC client connected; `wf-recorder`, also started by a shell's `exec`; `wl-mirror` | | | ✅ |
| | `wayvnc` with no client connected; a terminal (`foot`) | | | not counted, as intended |
| | `grim` (one screenshot) | | | not counted, as intended |
| Virtual X server (Xvfb) | `xwd`, ImageMagick's `import`, `ffmpeg -f x11grab` | | | ✅ |

Not tested yet: TeamViewer, Discord's desktop app, screen sharing in Zoom's desktop app, and an
installed AnyDesk, which runs as a Windows service.

## What it cannot see

Some programs capture the screen in ways that leave nothing a normal user can read: no
service starts, no event is logged, no device is opened. **While they capture, the light stays
grey.**

- **Windows**: the light sees captures made through Windows.Graphics.Capture and through
  Desktop Duplication (DXGI), the ways browsers, Teams, OBS and AnyDesk capture the screen (Chrome and
  Edge use the first, Firefox, Teams and AnyDesk the second). Programs that copy the screen with GDI (BitBlt), for
  example `ffmpeg -f gdigrab` or .NET's `CopyFromScreen`, are seen only if Windows lets the
  light read its event traces: when your account is in the "Performance Log Users" group, or
  when the light runs as administrator. The settings show whether your account is in the group
  (Detection, "Programs that copy the screen with GDI"), and if it is not, "Join the group" adds
  it, once you approve Windows' administrator prompt; then sign out and in again. (By hand, as
  administrator: `net localgroup "Performance Log Users" <your user name> /add`.) Without it,
  GDI captures are not seen, and `errors.log` says so once. A GDI copy of a window's own
  image (OBS's Window Capture with the BitBlt method) is never seen: Windows logs no event for
  it, unlike a copy of the screen. TeamViewer, Discord's desktop app and screen
  sharing in Zoom's desktop app **have not been tested yet**; Meet, Discord and Zoom in a
  browser are seen, since the browser captures.
- **Windows**: a capture by a program run as administrator, or by another user, is seen, but
  its program cannot be named or closed: it shows as "unknown program".
- **Linux**: on Wayland the light sees screen sharing through PipeWire, whatever the desktop:
  the compositor (KWin, Mutter, the wlroots portal) publishes every screen or window capture as
  a PipeWire video stream, the one the portal hands to browsers, OBS and video calls (tested on
  Plasma 6.8 and GNOME 51). Captures that bypass PipeWire (wlr-screencopy: `grim`, `wf-recorder`,
  `wayvnc`, `wl-mirror`) are reported by niri 26.04 or later and, without the program, by
  Hyprland; sway, labwc and river report them to no one (river only to its window manager, which
  may pass them on). So the light also looks for the programs themselves: your processes whose
  program or libraries carry wlr-screencopy's code, apart from the compositor and the portal. It
  sees programs, not captures: such a program counts while it runs, even when it is not
  capturing at that moment (`swaylock-effects` with `--screenshots`, OBS with the `wlrobs`
  plugin); a VNC server counts only while a client is connected; and `wf-recorder` keeps
  counting after Ctrl-C until it exits, which on a still screen waits for something to move. A
  program that captures only through the newer ext-image-copy-capture protocol is not looked
  for, since many programs that never capture carry its code (`alacritty`, for one). A program
  that publishes a video stream of its own into PipeWire also counts as sharing the screen
  while another program reads it. In an X11 session it sees the programs that copy an area of
  at least a quarter of the screen, from the screen itself or from
  another program's window: screenshot tools, `ffmpeg -f x11grab`, and browsers sharing the whole
  screen (tested with `xwd`, ImageMagick's `import` and `ffmpeg`, not yet with a browser). It
  does not see programs that read the screen another way, such as OBS's window capture
  (Composite and OpenGL) or a browser sharing a single window, nor anything on an X server
  without the RECORD extension.
- **Screen reads (GDI on Windows, X11 on Linux)**: a program counts as sharing the screen only
  once it has kept reading it for 3 seconds (setting "Screen reads count after"), because
  ordinary programs read it once now and then: Thunderbird and Firefox whenever they open a
  page, Teams when it turns on the webcam. So a single screenshot taken this way is not seen;
  set the setting to "First read" to see every read.
- Windows marks a capture with a yellow border only if the capturing program asks for it
  (ffmpeg, for one, does not), so the border is no substitute.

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
  dependencies (PySide6; on Windows also pycaw and comtypes, on Linux python-xlib) the first time.
- Windows 11.
- Linux with PipeWire or PulseAudio and a tray that shows StatusNotifierItem icons. KDE
  Plasma has one; GNOME has one only with the AppIndicator extension (Ubuntu turns it on; on
  Fedora `sudo dnf install gnome-shell-extension-appindicator`, then
  `gnome-extensions enable appindicatorsupport@rgcjonas.gmail.com`). Without a tray the frame,
  the message and the question still show, but there is no icon and no menu.
  On Fedora: `sudo dnf install pulseaudio-utils pipewire-utils xcb-util-cursor`
  (`pactl` to mute the microphones and to read them on PulseAudio, `pw-dump` for the
  microphone, the webcam and screen sharing through PipeWire, `pw-play` for the alarm, and the
  library Qt's X11 backend needs).
  **The Linux part has been tested on Fedora 45, in a virtual machine, in a Plasma 6.8.4
  Wayland session and in a GNOME 51 session**: a virtual microphone recorded through
  PulseAudio and PipeWire (level meters, as pavucontrol's and GNOME's sound settings, are left
  out) and through EasyEffects, a virtual sound card (`snd-aloop`) recorded straight from ALSA,
  the kernel's virtual
  webcam (`vivid`) opened directly and through PipeWire, GNOME Snapshot from Flathub on that
  webcam, screen sharing through the portal, `wayvnc`, `wf-recorder` and `wl-mirror` on sway 1.12,
  labwc 0.20.2 and river 0.5.1, `wayvnc` on niri 26.04 (these nested in GNOME), the same and
  `grim` on Hyprland 0.57 (on the virtual GPU), the frame, the message, the tray icon, the question, the turn-off and "Reconnect" work (the
  alarm and Quit were tested on Plasma). X11 captures were tested only on a virtual X server,
  since Fedora 45 has no X11 session.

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
| `cam_mic_log.csv` | one row per session: `start`, `stop`, `seconds`, `type` (Microphone, Webcam or Screen), `device`, `program` |
| `settings.json` | N minutes, X seconds, the frame's settings, and what "Reconnect" must undo |
| `errors.log` | errors, with their traceback |
| `alarm.wav` | the alarm's sound, written at the first use; replace it with another WAV file to change it |

## How it works

| | Windows (`backend_windows.py`) | Linux (`backend_linux.py`) |
| --- | --- | --- |
| microphone in use | WASAPI audio sessions in the Active state on every capture device | <ul><li>**PipeWire**: the clients with an active link from a microphone node (`media.class` `Audio/Source`, or `Audio/Source/Virtual` as EasyEffects' microphone) (`pw-dump`). Level meters (streams marked `stream.monitor`: pavucontrol's bars, GNOME's sound settings) and PipeWire's own loopbacks do not count, nor do paused streams, nor a virtual microphone's own chain (EasyEffects' filters, nodes in its `node.group` or `node.link-group`), so the program reading the virtual microphone is named. A program connected through pipewire-pulse is named by the PID it gives itself</li><li>**straight from the sound card (ALSA)**, past PipeWire or PulseAudio: the capture devices in the `RUNNING` state and their owner (`/proc/asound/card*/pcm*c/sub*/status`), the sound servers' own recordings excluded</li><li>**PulseAudio, or without `pw-dump`**: the recording streams (`pactl -f json list source-outputs`), monitor sources, paused streams and level meters excluded (PulseAudio does not mark them: they go by the name of the volume control, `application.id`, as in GNOME Shell and plasma-pa)</li></ul> |
| webcam in use | Media Foundation's sensor activity monitor (`MFCreateSensorActivityMonitor`) | <ul><li>processes holding a camera's `/dev/video*` open (`/proc/<pid>/fd`), looked for only when inotify reports a device opened or closed, and every 30 seconds; devices that capture nothing (codecs, metadata nodes) skipped, as udev's `ID_V4L_CAPABILITIES` tells</li><li>programs reading a camera through PipeWire (Flatpak apps, through the camera portal): the clients with an active link from a camera node (`media.class` `Video/Source`) (`pw-dump`)</li></ul> |
| screen shared | <ul><li>**Windows.Graphics.Capture**: the per-user service `CaptureService_<id>` runs while any capture does, and the program is the one with a thread started in `GraphicsCapture.dll`</li><li>**Desktop Duplication**: the graphics kernel's list of the processes duplicating each monitor (`D3DKMTEscape` with `D3DKMT_ESCAPE_OUTPUTDUPL_SNAPSHOT`, an idea taken from [ScreenLight](https://github.com/Zephkek/ScreenLight))</li><li>**GDI**: each read of the screen logs an event of Windows' Win32k provider (event 1, with the same `Type` as the 1-pixel read the light makes at start), received through a real-time ETW session, as ScreenLight does too</li></ul> | <ul><li>**Wayland, any desktop**: the clients with an active link from a video stream that a program publishes in PipeWire (`media.class` `Stream/Output/Video`: the screencasts of KWin, Mutter and the wlroots portal) (`pw-dump`). A client connected through the portal carries the portal's PID (`pipewire.sec.pid`), so it is named by the PID it gives itself, or, in a Flatpak sandbox, whose PIDs are its own, by the oldest process with its name in the app the portal names (`pipewire.access.portal.app_id`, matched with the sandbox's `/.flatpak-info`); otherwise it is shown as the portal, which is never closed. Previews do not count: Plasma's taskbar thumbnails and the share dialog of KDE's portal</li><li>**niri and Hyprland**, captures that bypass PipeWire (wlr-screencopy): niri's event stream (`$NIRI_SOCKET`: `CastStartedOrChanged` with kind `WlrScreencopy`, `is_active` and the program's `pid`); Hyprland's event socket (`.socket2.sock`: `screencastv2` with each capture session's start and stop, no program), shown as an unknown program while no PipeWire screencast runs nor a program below is found</li><li>**wlr-screencopy, on any desktop but GNOME and KDE** (whose compositors do not offer it): your processes whose program or loaded libraries (`/proc/<pid>/maps`) carry the interface name `zwlr_screencopy_manager_v1` or `zwlr_export_dmabuf_manager_v1`, apart from the compositor (the owner of a listening Wayland socket in `/proc/net/unix`) and the portal; a TCP server (`wayvnc`) counts only while a connection is established (`/proc/net/tcp`). Each file is read once, a process again when it runs another program (`exec`). The only sign of these captures on sway, labwc and river, which report them to no one. Like GDI and X11 reads, they count once they last the time set in the settings (3 seconds), so a screenshot does not</li><li>**X11 session**: the requests that read the screen (GetImage, MIT-SHM's ShmGetImage, CopyArea from the root window), copied to the light by the X server's RECORD extension, and their process from X-Resource (python-xlib)</li></ul> |
| microphone off | mute every capture device | `pactl set-source-mute` on every microphone; SIGTERM to the programs recording straight from the sound card (ALSA) |
| webcam or screen sharing off | end the process (TerminateProcess) | SIGTERM to the process |

The devices are read twice a second, in a thread of their own (on Windows, the programs that
capture the screen every 5 seconds while a capture runs; GDI reads as Windows reports them,
1-2 seconds late; on Linux, PipeWire's graph is kept up to date by `pw-dump --monitor`, which
prints only what changes, so no `pw-dump` is started at each read, and the processes holding a
webcam open are looked for only after inotify reports one opened or closed); the interface is Qt
(PySide6).

## Limits

- Closing the program that uses the webcam or shares the screen is abrupt on Windows: what is
  not saved in that program is lost. If it is a browser, the whole browser closes, not only
  the tab.
- The webcam's privacy switch cannot be used instead: set through the registry, it neither
  stopped a running stream nor blocked a new one in our tests.
- A microphone muted inside a program (Teams' mute button, for one) usually stays open: the
  program keeps recording and only stops sending, so the light stays on. To close it, use
  "No, turn everything off" or the microphone's own switch.
- A session shorter than half a second can be missed. Sessions still open when the computer
  shuts down are not logged.
- On Linux with PulseAudio instead of PipeWire, level meters are told apart only by name, as
  GNOME and KDE do (pavucontrol and GNOME's and KDE's volume controls): another program's meter
  counts as a program recording.
- On Windows, Media Foundation may not see every camera driver or virtual camera.

## License

MIT, see [LICENSE](LICENSE).
