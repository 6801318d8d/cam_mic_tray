"""Linux: who uses a microphone or a camera, and how to cut them off.

Microphones: the recording streams (source-outputs) of PipeWire or PulseAudio, read with
`pactl -f json` (on Fedora in the package pulseaudio-utils). Streams from a monitor source
(recording what the speakers play) are not microphones and are skipped, as are paused
(corked) ones.
Cameras: the processes holding a /dev/video* device open (from /proc/<pid>/fd), named after
/sys/class/video4linux/<device>/name. Only your own processes can be seen.
Screen sharing (KDE Plasma on Wayland): KWin's PipeWire stream nodes, named kwin-screencast-* (in
media.name since KWin 6.8, whose node.name is kwin_wayland),
exist only while something captures the screen or a window; the programs capturing are the
PipeWire clients linked to them (`pw-dump`, on Fedora in the package pipewire-utils).
Screen reads in an X11 session: X11 has no broker, any program may read the screen. The X server's
RECORD extension copies to us the requests that read pixels (GetImage, MIT-SHM's ShmGetImage, and
CopyArea from the root window), and X-Resource names the process that sent them (python-xlib).
Reads through other paths (Composite and OpenGL, as OBS's window capture) are not seen.
"""

import json
import os
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

# Never closed: they serve every program's sound, and a camera shared through the PipeWire
# portal (Flatpak apps) shows up as theirs. /proc/<pid>/comm keeps 15 characters.
SHARED = ("pipewire", "wireplumber", "xdg-desktop-por")


_x11 = {}  # X11 session: the control connection, the screen's area, each client's last screen read and PID, error
X11_WINDOW = 2.0  # seconds a program stays listed after its last screen read


def start():
    """In an X11 session, watch the requests that read the screen, in a thread of their own. Off without
    python-xlib, or when the X server lacks RECORD or X-Resource."""
    env = os.environ.get
    if not (env("XDG_SESSION_TYPE") == "x11" or (env("DISPLAY") and not env("WAYLAND_DISPLAY"))):
        return
    try:
        from Xlib import display, error
        from Xlib.ext import record, res
    except ImportError:
        return
    # RECORD's data connection blocks while it records; ask serves the recording thread, ctl the polling one
    ctl, rec, ask = display.Display(), display.Display(), display.Display()
    if not (ctl.has_extension("RECORD") and ctl.has_extension("X-Resource")):
        return
    mask, shm = ctl.display.info.resource_id_mask, ctl.query_extension("MIT-SHM")
    shm_major = shm.major_opcode if shm else None
    only = lambda core=(0, 0), ext=(0, 0, 0, 0): {
        "core_requests": core, "core_replies": (0, 0), "ext_requests": ext, "ext_replies": (0, 0, 0, 0),
        "delivered_events": (0, 0), "device_events": (0, 0), "errors": (0, 0),
        "client_started": False, "client_died": False}
    ranges = [only(core=(62, 62)), only(core=(73, 73))]  # CopyArea, GetImage; not 62-73, every drawing request
    if shm_major:
        ranges.append(only(ext=(shm_major, shm_major, 4, 4)))  # ShmGetImage
    ctx = ctl.record_create_context(0, [record.AllClients], ranges)

    def pid_of(client):
        try:
            ids = ask.res_query_client_ids([{"client": client, "mask": res.LocalClientPIDMask}]).ids
        except error.XError:  # the client just left
            return 0
        return next((i.value[0] for i in ids if i.value), 0)

    def seen(reply):
        if reply.category == record.FromClient and x11_capture(
                reply.data, reply.id_base, mask, _x11["area"], shm_major, reply.client_swapped):
            now, last = time.monotonic(), _x11["seen"].get(reply.id_base)
            # asked now, while a one-shot screenshot tool is still connected; again after a pause, as the
            # server gives a client's number to a new client once it leaves
            pid = last[1] if last and now - last[0] <= X11_WINDOW else pid_of(reply.id_base)
            _x11["seen"][reply.id_base] = (now, pid)

    def watch():
        try:
            rec.record_enable_context(ctx, seen)  # returns only if the X server goes away
        except Exception:
            _x11["error"] = traceback.format_exc()

    _x11.update(ctl=ctl, seen={}, area=_area(ctl))
    threading.Thread(target=watch, daemon=True).start()


def _area(ctl):
    g = ctl.screen().root.get_geometry()
    return g.width * g.height


def x11_capture(data, client, mask, area, shm_major, swapped=False):
    """Whether a recorded X request reads at least a quarter of the screen from a drawable its client does not
    own: GetImage or MIT-SHM's ShmGetImage of the root window or of another program's window (screenshots,
    ffmpeg x11grab), or CopyArea from the root window (how browsers share the screen)."""
    order = ("<" if sys.byteorder == "big" else ">") if swapped else "="
    op = data[0]
    # shortcut: a quarter of the whole X screen, so with 5 or more monitors a capture of one is missed
    if (op == 73 or (op == shm_major and data[1] == 4)) and len(data) >= 16:  # drawable, x, y, width, height
        drawable, w, h = struct.unpack_from(order + "I4xHH", data, 4)
        return drawable & ~mask != client and 4 * w * h >= area
    if op == 62 and len(data) >= 28:  # CopyArea: source, destination, gc, 4 coordinates, width, height
        src, w, h = struct.unpack_from(order + "I16xHH", data, 4)
        return src & ~mask == 0 and 4 * w * h >= area  # 0: a window of the server's, the root
    return False


def x11_readers(seen, now):
    """{("screen", "X11", pid)} for the clients that read the screen in the last X11_WINDOW seconds, except us."""
    return {("screen", "X11", pid) for when, pid in seen.copy().values()
            if now - when <= X11_WINDOW and pid != os.getpid()}


def _x11_screens():
    if "error" in _x11:
        raise RuntimeError(f"X11 screen watch stopped:\n{_x11['error']}")
    if "ctl" not in _x11:
        return set()
    _x11["area"] = _area(_x11["ctl"])  # monitors plugged or unplugged
    return x11_readers(_x11["seen"], time.monotonic())


def _pactl(*args):
    return subprocess.run(["pactl", *args], capture_output=True, text=True, check=True, timeout=5).stdout


def _microphones(sources):
    """The sources that are microphones: not the monitor of an output."""
    return [s for s in sources
            if not s["name"].endswith(".monitor")
            and s.get("monitor_of_sink") in (None, "", "n/a")
            and s.get("properties", {}).get("device.class") != "monitor"]


def mic_streams(sources, outputs, clients=()):
    """{("microphone", microphone name, pid)} from `pactl -f json list sources`, `list source-outputs` and `list clients`
    (programs that record through PipeWire directly, such as pw-record, give their pid only on their client)."""
    by_index = {s["index"]: s for s in _microphones(sources)}
    client_pid = {c["index"]: c.get("properties", {}).get("application.process.id") for c in clients}
    out = set()
    for o in outputs:
        src = by_index.get(o.get("source"))
        pid = int(o.get("properties", {}).get("application.process.id")
                  or client_pid.get(int(o.get("client") or -1)) or 0)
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
    # KWin 6.8 names every stream node kwin_wayland and puts kwin-screencast-<output> in media.name
    casts = {o["id"] for o in objs if o.get("type", "").endswith(":Node")
             and any(str(props(o).get(k, "")).startswith("kwin-screencast-") for k in ("node.name", "media.name"))}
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
    return (mic_streams(sources, json.loads(_pactl("-f", "json", "list", "source-outputs")),
                        json.loads(_pactl("-f", "json", "list", "clients"))) | cam_streams()
            | _screens() | _x11_screens())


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
