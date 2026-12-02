"""Linux: who uses a microphone or a camera, and how to cut them off.

Microphones: the recording streams (source-outputs) of PipeWire or PulseAudio, read with
`pactl -f json` (on Fedora in the package pulseaudio-utils). Streams from a monitor source
(recording what the speakers play) are not microphones and are skipped, as are paused
(corked) ones.
Cameras: the processes holding a /dev/video* device open (from /proc/<pid>/fd), named after
/sys/class/video4linux/<device>/name. Only your own processes can be seen.
Screen sharing (KDE Plasma on Wayland): KWin's PipeWire stream nodes, named kwin-screencast-*,
exist only while something captures the screen or a window; the programs capturing are the
PipeWire clients linked to them (`pw-dump`, on Fedora in the package pipewire-utils). On X11
any program can read the screen without a trace, and is not seen.
"""

import json
import os
import signal
import subprocess
from pathlib import Path

# Never closed: they serve every program's sound, and a camera shared through the PipeWire
# portal (Flatpak apps) shows up as theirs. /proc/<pid>/comm keeps 15 characters.
SHARED = ("pipewire", "wireplumber", "xdg-desktop-por")


def start():
    """Nothing to set up on Linux (Windows starts its camera monitor here)."""


def _pactl(*args):
    return subprocess.run(["pactl", *args], capture_output=True, text=True, check=True, timeout=5).stdout


def _microphones(sources):
    """The sources that are microphones: not the monitor of an output."""
    return [s for s in sources
            if not s["name"].endswith(".monitor")
            and s.get("monitor_of_sink") in (None, "", "n/a")
            and s.get("properties", {}).get("device.class") != "monitor"]


def mic_streams(sources, outputs):
    """{("microphone", microphone name, pid)} from `pactl -f json list sources` and `list source-outputs`."""
    by_index = {s["index"]: s for s in _microphones(sources)}
    out = set()
    for o in outputs:
        src = by_index.get(o.get("source"))
        pid = int(o.get("properties", {}).get("application.process.id") or 0)
        if src and pid and not o.get("corked"):
            out.add(("microphone", src.get("description") or src["name"], pid))
    return out


def _camera_name(device):
    try:
        return Path("/sys/class/video4linux", Path(device).name, "name").read_text().strip()
    except OSError:
        return device


def cam_streams():
    """{("webcam", camera name, pid)} for every process holding a /dev/video* device open."""
    out = set()
    for fd_dir in Path("/proc").glob("[0-9]*/fd"):
        try:
            fds = list(fd_dir.iterdir())
        except OSError:  # another user's process, or one that just ended
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.startswith("/dev/video"):
                out.add(("webcam", _camera_name(target), int(fd_dir.parent.name)))
    return out


def screen_streams(objs, comm=lambda pid: Path(f"/proc/{pid}/comm").read_text().strip()):
    """{("screen", "Screen capture", pid)} from `pw-dump`: the clients linked to a KWin screencast node;
    pid 0 if one runs but its client cannot be found."""
    props = lambda o: ((o or {}).get("info") or {}).get("props") or {}
    by_id = {o.get("id"): o for o in objs}
    casts = {o["id"] for o in objs
             if o.get("type", "").endswith(":Node") and str(props(o).get("node.name", "")).startswith("kwin-screencast-")}
    out = set()
    for link in objs:
        info = link.get("info") or {}
        if link.get("type", "").endswith(":Link") and info.get("output-node-id") in casts:
            client = by_id.get(int(props(by_id.get(info.get("input-node-id"))).get("client.id") or -1))
            pid = int(props(client).get("pipewire.sec.pid") or props(client).get("application.process.id") or 0)
            try:
                if pid and comm(pid) == "plasmashell":  # taskbar thumbnails of windows, not a capture
                    continue
            except OSError:
                pass
            out.add(("screen", "Screen capture", pid))
    return out or ({("screen", "Screen capture", 0)} if casts else set())


def _screens():
    try:
        dump = subprocess.run(["pw-dump"], capture_output=True, text=True, check=True, timeout=5).stdout
    except FileNotFoundError:  # pipewire-utils not installed: screen sharing is not watched
        return set()
    return screen_streams(json.loads(dump))


def sessions():
    sources = json.loads(_pactl("-f", "json", "list", "sources"))
    return mic_streams(sources, json.loads(_pactl("-f", "json", "list", "source-outputs"))) | cam_streams() | _screens()


def program(pid):
    if not pid:
        return "unknown program"
    for read in (lambda: os.readlink(f"/proc/{pid}/exe"), lambda: Path(f"/proc/{pid}/comm").read_text().strip()):
        try:
            return read()
        except OSError:
            pass
    return f"PID {pid}"


def mute_microphones():
    """Mute every microphone not muted yet; return their names, for unmute_microphones()."""
    muted = [s["name"] for s in _microphones(json.loads(_pactl("-f", "json", "list", "sources"))) if not s.get("mute")]
    for name in muted:
        _pactl("set-source-mute", name, "1")
    return muted


def unmute_microphones(names):
    for name in names:
        subprocess.run(["pactl", "set-source-mute", name, "0"], capture_output=True, timeout=5)  # unplugged meanwhile: nothing to do


def play(path):
    """Play a WAV file without waiting: pw-play (pipewire-utils), else paplay (pulseaudio-utils)."""
    for player in ("pw-play", "paplay"):
        try:
            subprocess.Popen([player, str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        except FileNotFoundError:
            pass


def close_program(pid):
    """Ask the process to end (SIGTERM); return why not, or None once done."""
    try:
        name = Path(f"/proc/{pid}/comm").read_text().strip()
        if name.startswith(SHARED):
            return f"{name} serves the sound and webcams of every program: not closing it"
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        return str(e)
    return None
