"""Windows: who uses a microphone or a camera, and how to cut them off.

Microphones: the WASAPI audio sessions of every active capture endpoint; a session in the
Active state is a process recording from that microphone (muted or not).
Cameras: Media Foundation's sensor activity monitor (MFCreateSensorActivityMonitor), which
reports every process streaming from a camera.

The registry ConsentStore (CapabilityAccessManager\\ConsentStore\\{microphone,webcam},
LastUsedTimeStop == 0), read by most tools of this kind, is no longer written since the
October 2026 cumulative updates of Windows 11 (also thewh1teagle/vibe issue #1701), so it is
not used. Its privacy toggle ("Value" = "Deny") is not used either: set in the registry, it
neither stopped a running stream nor blocked a new one.
"""

import ctypes
import os
import signal
import winreg
from ctypes import HRESULT, POINTER, byref, c_int, create_unicode_buffer
from ctypes.wintypes import BOOL, FILETIME, HANDLE, LPCWSTR, LPWSTR, ULONG

import comtypes
from comtypes import COMMETHOD, GUID, COMObject, IUnknown
from pycaw.api.audiopolicy import IAudioSessionControl2, IAudioSessionManager2
from pycaw.api.mmdeviceapi import IMMDeviceEnumerator
from pycaw.constants import CLSID_MMDeviceEnumerator, DEVICE_STATE, EDataFlow
from pycaw.utils import AudioUtilities

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.OpenProcess.restype = HANDLE
kernel32.CloseHandle.argtypes = [HANDLE]
kernel32.QueryFullProcessImageNameW.argtypes = [HANDLE, ULONG, LPWSTR, POINTER(ULONG)]


# Media Foundation sensor activity interfaces (mfidl.h, Windows SDK 10.0.26100)
class IMFSensorProcessActivity(IUnknown):
    _iid_ = GUID("{39DC7F4A-B141-4719-813C-A7F46162A2B8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetProcessId", (["out"], POINTER(ULONG), "pid")),
        COMMETHOD([], HRESULT, "GetStreamingState", (["out"], POINTER(BOOL), "streaming")),
        COMMETHOD([], HRESULT, "GetStreamingMode", (["out"], POINTER(c_int), "mode")),
        COMMETHOD([], HRESULT, "GetReportTime", (["out"], POINTER(FILETIME), "time")),
    ]


class IMFSensorActivityReport(IUnknown):
    _iid_ = GUID("{3E8C4BE1-A8C2-4528-90DE-2851BDE5FEAD}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetFriendlyName",
                  (["in"], LPWSTR, "name"), (["in"], ULONG, "size"), (["out"], POINTER(ULONG), "written")),
        COMMETHOD([], HRESULT, "GetSymbolicLink",
                  (["in"], LPWSTR, "link"), (["in"], ULONG, "size"), (["out"], POINTER(ULONG), "written")),
        COMMETHOD([], HRESULT, "GetProcessCount", (["out"], POINTER(ULONG), "count")),
        COMMETHOD([], HRESULT, "GetProcessActivity",
                  (["in"], ULONG, "index"), (["out"], POINTER(POINTER(IMFSensorProcessActivity)), "activity")),
    ]


class IMFSensorActivitiesReport(IUnknown):
    _iid_ = GUID("{683F7A5E-4A19-43CD-B1A9-DBF4AB3F7777}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetCount", (["out"], POINTER(ULONG), "count")),
        COMMETHOD([], HRESULT, "GetActivityReport",
                  (["in"], ULONG, "index"), (["out"], POINTER(POINTER(IMFSensorActivityReport)), "report")),
        COMMETHOD([], HRESULT, "GetActivityReportByDeviceName",
                  (["in"], LPCWSTR, "name"), (["out"], POINTER(POINTER(IMFSensorActivityReport)), "report")),
    ]


class IMFSensorActivitiesReportCallback(IUnknown):
    _iid_ = GUID("{DE5072EE-DBE3-46DC-8A87-B6F631194751}")
    _methods_ = [COMMETHOD([], HRESULT, "OnActivitiesReport",
                           (["in"], POINTER(IMFSensorActivitiesReport), "report"))]


class IMFSensorActivityMonitor(IUnknown):
    _iid_ = GUID("{D0CEF145-B3F4-4340-A2E5-7A5080CA05CB}")
    _methods_ = [COMMETHOD([], HRESULT, "Start"), COMMETHOD([], HRESULT, "Stop")]


CAMS = frozenset()  # {("webcam", camera name, pid)} streaming, from the latest report


class CameraWatcher(COMObject):
    _com_interfaces_ = [IMFSensorActivitiesReportCallback]

    def IMFSensorActivitiesReportCallback_OnActivitiesReport(self, this, report):
        global CAMS
        cams = set()
        for i in range(report.GetCount()):
            r = report.GetActivityReport(i)
            name = create_unicode_buffer(256)
            r.GetFriendlyName(name, 256)
            for j in range(r.GetProcessCount()):
                a = r.GetProcessActivity(j)
                if a.GetStreamingState():
                    cams.add(("webcam", name.value, a.GetProcessId()))
        CAMS = frozenset(cams)  # each report lists every active camera: replace, not merge
        return 0


_monitor = None  # (watcher, monitor): kept alive while it must report


def start():
    """Call once in the thread that will call sessions(): COM, and the camera monitor."""
    global _monitor
    comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)  # Media Foundation calls back on its own threads
    mfplat, sensors = ctypes.WinDLL("mfplat"), ctypes.WinDLL("mfsensorgroup")
    mfplat.MFStartup.restype = sensors.MFCreateSensorActivityMonitor.restype = HRESULT  # raises on failure
    mfplat.MFStartup(0x20070, 0)  # MF_VERSION, MFSTARTUP_FULL: without it the monitor fails with 0xC00D3E85
    watcher, monitor = CameraWatcher(), POINTER(IMFSensorActivityMonitor)()
    sensors.MFCreateSensorActivityMonitor(watcher.QueryInterface(IMFSensorActivitiesReportCallback), byref(monitor))
    monitor.Start()
    _monitor = watcher, monitor


_mic_names = {}  # endpoint id -> friendly name


def _capture_endpoints():
    enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_INPROC_SERVER)
    endpoints = enum.EnumAudioEndpoints(EDataFlow.eCapture.value, DEVICE_STATE.ACTIVE.value)
    return [endpoints.Item(i) for i in range(endpoints.GetCount())]


def sessions():
    """{(kind, device name, pid)}: every capture stream and every camera stream running now."""
    out = set(CAMS)
    for dev in _capture_endpoints():
        dev_id = dev.GetId()
        if dev_id not in _mic_names:
            _mic_names[dev_id] = AudioUtilities.CreateDevice(dev).FriendlyName
        manager = dev.Activate(IAudioSessionManager2._iid_, comtypes.CLSCTX_ALL, None)
        streams = manager.QueryInterface(IAudioSessionManager2).GetSessionEnumerator()
        for j in range(streams.GetCount()):
            s = streams.GetSession(j).QueryInterface(IAudioSessionControl2)
            if s.GetState() == 1 and s.GetProcessId():  # AudioSessionStateActive; pid 0 = system sounds
                out.add(("microphone", _mic_names[dev_id], s.GetProcessId()))
    return out


def program(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return f"PID {pid}"
    try:
        buf, size = create_unicode_buffer(1024), ULONG(1024)
        return buf.value if kernel32.QueryFullProcessImageNameW(h, 0, buf, byref(size)) else f"PID {pid}"
    finally:
        kernel32.CloseHandle(h)


def mute_microphones():
    """Mute every microphone not muted yet; return their ids, for unmute_microphones()."""
    muted = []
    for dev in AudioUtilities.GetAllDevices(EDataFlow.eCapture.value, DEVICE_STATE.ACTIVE.value):
        if not dev.EndpointVolume.GetMute():
            dev.EndpointVolume.SetMute(1, None)
            muted.append(dev.id)
    return muted


def unmute_microphones(ids):
    for dev in AudioUtilities.GetAllDevices(EDataFlow.eCapture.value, DEVICE_STATE.ACTIVE.value):
        if dev.id in ids:
            dev.EndpointVolume.SetMute(0, None)


def close_program(pid):
    """End the process (TerminateProcess); return why not, or None once done."""
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        return str(e)
    return None


def promote(tooltip):
    """Keep our tray icons out of the overflow area: every entry Explorer created for them."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\NotifyIconSettings") as key:
        for i in range(winreg.QueryInfoKey(key)[0]):
            with winreg.OpenKey(key, winreg.EnumKey(key, i), 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                try:
                    if winreg.QueryValueEx(k, "InitialTooltip")[0] != tooltip:
                        continue
                except OSError:
                    continue
                winreg.SetValueEx(k, "IsPromoted", 0, winreg.REG_DWORD, 1)
