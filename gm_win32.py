"""Native Windows backend: DPI awareness, window management, GDI capture and SendInput IO.

Pure ctypes + NumPy — no pywin32, mss, or pyautogui dependencies required.
"""
import ctypes
import sys
import threading
import time

import numpy as np

IS_WINDOWS = sys.platform == 'win32'

# Win32 constants
SW_RESTORE = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
MONITOR_DEFAULTTONEAREST = 2
SRCCOPY = 0x00CC0020
DIB_RGB_COLORS = 0
BI_RGB = 0
PW_RENDERFULLCONTENT = 0x00000002

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001
ES_DISPLAY_REQUIRED = 0x00000002

MB_ICONEXCLAMATION = 0x00000030
FLASHW_ALL = 3
FLASHW_TIMERNOFG = 12
VK_F8 = 0x77

VK_MAP = {
    ' ': 0x20, 'space': 0x20,
    'left': 0x25, 'up': 0x26, 'right': 0x27, 'down': 0x28,
    'enter': 0x0D, 'return': 0x0D,
    'esc': 0x1B, 'escape': 0x1B,
    'tab': 0x09, 'backspace': 0x08,
    'shift': 0x10, 'ctrl': 0x11, 'control': 0x11, 'alt': 0x12,
    **{f'f{i}': 0x6F + i for i in range(1, 13)},
}
EXTENDED_VKS = {0x25, 0x26, 0x27, 0x28}  # arrow keys


def vk_code(key):
    """Map a key name ('a', 'space', 'left', '3', ...) to a Win32 virtual-key code."""
    name = str(key).lower()
    if name in VK_MAP:
        return VK_MAP[name]
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    raise ValueError(f"Unsupported key '{key}'")


def normalize_pointer(screen_x, screen_y, vx, vy, vw, vh):
    """Convert screen pixels to Win32 SendInput virtual-desktop absolute coords (0..65535)."""
    nx = round((int(screen_x) - int(vx)) * 65535 / max(int(vw) - 1, 1))
    ny = round((int(screen_y) - int(vy)) * 65535 / max(int(vh) - 1, 1))
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def score_window(title, exe_name='', is_foreground=False):
    """Score a top-level window candidate for Gridmere; 0 means not the game."""
    title_l = (title or '').strip().lower()
    exe_l = exe_name.replace('\\', '/').rsplit('/', 1)[-1].lower() if exe_name else ''
    if 'gridmere fisher' in title_l:
        return 0
    bonus = 1 if is_foreground else 0
    if exe_l == 'gridmere.exe' and title_l == 'gridmere':
        return 30 + bonus
    if exe_l == 'gridmere.exe' and title_l:
        return 20 + bonus
    if title_l == 'gridmere':
        return 10 + bonus
    return 0


def dib_to_bgr(data_ptr, width, height):
    """Copy a top-down 32-bpp BGRA DIB buffer into a contiguous BGR uint8 array."""
    if not data_ptr or width <= 0 or height <= 0:
        raise RuntimeError(f'Invalid Win32 capture dimensions ({width}x{height})')
    size = width * height * 4
    buf = (ctypes.c_ubyte * size).from_address(data_ptr)
    pixels = np.ndarray((height, width, 4), dtype=np.uint8, buffer=buf)
    return np.ascontiguousarray(pixels[:, :, :3])


# --- Win32 C structures (fixed-width types so layout matches Windows x86/x64) --

class _RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_int32), ('top', ctypes.c_int32),
                ('right', ctypes.c_int32), ('bottom', ctypes.c_int32)]


class _POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_int32), ('y', ctypes.c_int32)]


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [
        ('cbSize', ctypes.c_uint32),
        ('rcMonitor', _RECT),
        ('rcWork', _RECT),
        ('dwFlags', ctypes.c_uint32),
        ('szDevice', ctypes.c_wchar * 32),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ('biSize', ctypes.c_uint32),
        ('biWidth', ctypes.c_int32),
        ('biHeight', ctypes.c_int32),
        ('biPlanes', ctypes.c_uint16),
        ('biBitCount', ctypes.c_uint16),
        ('biCompression', ctypes.c_uint32),
        ('biSizeImage', ctypes.c_uint32),
        ('biXPelsPerMeter', ctypes.c_int32),
        ('biYPelsPerMeter', ctypes.c_int32),
        ('biClrUsed', ctypes.c_uint32),
        ('biClrImportant', ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', _BITMAPINFOHEADER), ('bmiColors', ctypes.c_uint32 * 3)]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ('dx', ctypes.c_int32),
        ('dy', ctypes.c_int32),
        ('mouseData', ctypes.c_uint32),
        ('dwFlags', ctypes.c_uint32),
        ('time', ctypes.c_uint32),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ('wVk', ctypes.c_uint16),
        ('wScan', ctypes.c_uint16),
        ('dwFlags', ctypes.c_uint32),
        ('time', ctypes.c_uint32),
        ('dwExtraInfo', ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [('uMsg', ctypes.c_uint32), ('wParamL', ctypes.c_uint16), ('wParamH', ctypes.c_uint16)]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [('mi', _MOUSEINPUT), ('ki', _KEYBDINPUT), ('hi', _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [('type', ctypes.c_uint32), ('union', _INPUT_UNION)]


class _FLASHWINFO(ctypes.Structure):
    _fields_ = [
        ('cbSize', ctypes.c_uint32),
        ('hwnd', ctypes.c_void_p),
        ('dwFlags', ctypes.c_uint32),
        ('uCount', ctypes.c_uint32),
        ('dwTimeout', ctypes.c_uint32),
    ]


_dpi_done = False
_libs = None
_ENUM_WINDOWS_PROC = ctypes.WINFUNCTYPE(ctypes.c_int32, ctypes.c_void_p, ctypes.c_ssize_t) if IS_WINDOWS else None


def _api():
    """Lazily bind Win32 DLLs with explicit argtypes/restypes for 64-bit safety."""
    global _libs
    if _libs is not None:
        return _libs
    if not IS_WINDOWS:
        raise RuntimeError('Win32 backend is only available on Windows.')
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    gdi32 = ctypes.WinDLL('gdi32', use_last_error=True)
    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)

    user32.EnumWindows.argtypes = [_ENUM_WINDOWS_PROC, ctypes.c_ssize_t]
    user32.EnumWindows.restype = ctypes.c_int32
    user32.IsWindow.argtypes, user32.IsWindow.restype = [ctypes.c_void_p], ctypes.c_int32
    user32.IsWindowVisible.argtypes, user32.IsWindowVisible.restype = [ctypes.c_void_p], ctypes.c_int32
    user32.IsIconic.argtypes, user32.IsIconic.restype = [ctypes.c_void_p], ctypes.c_int32
    user32.GetWindowTextLengthW.argtypes, user32.GetWindowTextLengthW.restype = [ctypes.c_void_p], ctypes.c_int32
    user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int32]
    user32.GetWindowTextW.restype = ctypes.c_int32
    user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
    user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
    user32.GetForegroundWindow.argtypes, user32.GetForegroundWindow.restype = [], ctypes.c_void_p
    user32.SetForegroundWindow.argtypes, user32.SetForegroundWindow.restype = [ctypes.c_void_p], ctypes.c_int32
    user32.BringWindowToTop.argtypes, user32.BringWindowToTop.restype = [ctypes.c_void_p], ctypes.c_int32
    user32.ShowWindow.argtypes, user32.ShowWindow.restype = [ctypes.c_void_p, ctypes.c_int32], ctypes.c_int32
    user32.AttachThreadInput.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
    user32.AttachThreadInput.restype = ctypes.c_int32
    user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    user32.GetClientRect.restype = ctypes.c_int32
    user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    user32.GetWindowRect.restype = ctypes.c_int32
    user32.ClientToScreen.argtypes = [ctypes.c_void_p, ctypes.POINTER(_POINT)]
    user32.ClientToScreen.restype = ctypes.c_int32
    user32.MonitorFromWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    user32.MonitorFromWindow.restype = ctypes.c_void_p
    user32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_MONITORINFOEXW)]
    user32.GetMonitorInfoW.restype = ctypes.c_int32
    user32.GetSystemMetrics.argtypes, user32.GetSystemMetrics.restype = [ctypes.c_int32], ctypes.c_int32
    user32.GetDC.argtypes, user32.GetDC.restype = [ctypes.c_void_p], ctypes.c_void_p
    user32.ReleaseDC.argtypes, user32.ReleaseDC.restype = [ctypes.c_void_p, ctypes.c_void_p], ctypes.c_int32
    user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    user32.PrintWindow.restype = ctypes.c_int32
    user32.MapVirtualKeyW.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
    user32.MapVirtualKeyW.restype = ctypes.c_uint32
    user32.SendInput.argtypes = [ctypes.c_uint32, ctypes.POINTER(_INPUT), ctypes.c_int32]
    user32.SendInput.restype = ctypes.c_uint32
    user32.GetAsyncKeyState.argtypes, user32.GetAsyncKeyState.restype = [ctypes.c_int32], ctypes.c_int16
    user32.MessageBeep.argtypes, user32.MessageBeep.restype = [ctypes.c_uint32], ctypes.c_int32
    user32.FlashWindowEx.argtypes, user32.FlashWindowEx.restype = [ctypes.POINTER(_FLASHWINFO)], ctypes.c_int32

    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [ctypes.c_void_p], ctypes.c_void_p
    gdi32.DeleteDC.argtypes, gdi32.DeleteDC.restype = [ctypes.c_void_p], ctypes.c_int32
    gdi32.CreateDIBSection.argtypes = [
        ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, ctypes.c_uint32,
    ]
    gdi32.CreateDIBSection.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.DeleteObject.argtypes, gdi32.DeleteObject.restype = [ctypes.c_void_p], ctypes.c_int32
    gdi32.BitBlt.argtypes = [
        ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32, ctypes.c_int32,
        ctypes.c_void_p, ctypes.c_int32, ctypes.c_int32, ctypes.c_uint32,
    ]
    gdi32.BitBlt.restype = ctypes.c_int32

    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int32, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [ctypes.c_void_p], ctypes.c_int32
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32),
    ]
    kernel32.QueryFullProcessImageNameW.restype = ctypes.c_int32
    kernel32.GetCurrentThreadId.argtypes, kernel32.GetCurrentThreadId.restype = [], ctypes.c_uint32
    kernel32.SetThreadExecutionState.argtypes = [ctypes.c_uint32]
    kernel32.SetThreadExecutionState.restype = ctypes.c_uint32

    _libs = (user32, gdi32, kernel32)
    return _libs


def enable_dpi_awareness():
    """Opt into per-monitor DPI awareness so capture and pointer pixels match 1:1."""
    global _dpi_done
    if _dpi_done or not IS_WINDOWS:
        return
    _dpi_done = True
    try:
        user32 = ctypes.WinDLL('user32')
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = ctypes.c_int32
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except (AttributeError, OSError):
        pass
    try:
        shcore = ctypes.WinDLL('shcore')
        shcore.SetProcessDpiAwareness.argtypes = [ctypes.c_int32]
        shcore.SetProcessDpiAwareness.restype = ctypes.c_int32
        if shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    try:
        ctypes.WinDLL('user32').SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def set_dark_titlebar(hwnd):
    """Enable the dark native Windows 10/11 title bar on a window handle (best effort)."""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32 = ctypes.WinDLL('user32')
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        user32.GetAncestor.restype = ctypes.c_void_p
        top = user32.GetAncestor(ctypes.c_void_p(hwnd), 2) or hwnd  # GA_ROOT = 2
        dwmapi = ctypes.WinDLL('dwmapi')
        dwmapi.DwmSetWindowAttribute.argtypes = [
            ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
        ]
        value = ctypes.c_int32(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (Win11 / Win10 2004+, Win10 1903)
            if dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(top), attr, ctypes.byref(value), 4) == 0:
                return
    except OSError:
        pass


def _window_title(user32, hwnd):
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ''
    buf = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buf, length + 1)
    return buf.value


def _process_image(user32, kernel32, hwnd):
    pid = ctypes.c_uint32(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ''
    proc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid.value)
    if not proc:
        return ''
    try:
        size = ctypes.c_uint32(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(proc, 0, buf, ctypes.byref(size)):
            return buf.value
        return ''
    finally:
        kernel32.CloseHandle(proc)


def _monitor_name(user32, hwnd):
    monitor = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
    if not monitor:
        return 'Display'
    info = _MONITORINFOEXW()
    info.cbSize = ctypes.sizeof(_MONITORINFOEXW)
    if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
        return info.szDevice.replace('\\\\.\\', '') or 'Display'
    return 'Display'


def client_rect(hwnd):
    """(left, top, width, height) of the window's client area in screen pixels."""
    user32, _, _ = _api()
    if not user32.IsWindow(hwnd):
        raise RuntimeError('Gridmere window was closed.')
    if user32.IsIconic(hwnd):
        raise RuntimeError('Gridmere window is minimized — restore it first.')
    rect = _RECT()
    if not user32.GetClientRect(hwnd, ctypes.byref(rect)):
        raise RuntimeError('Could not read Gridmere window geometry.')
    w, h = rect.right - rect.left, rect.bottom - rect.top
    if w <= 0 or h <= 0:
        raise RuntimeError('Gridmere window has zero size.')
    origin = _POINT(0, 0)
    if not user32.ClientToScreen(hwnd, ctypes.byref(origin)):
        raise RuntimeError('Could not map Gridmere window coordinates.')
    return origin.x, origin.y, w, h


def find_game(log=None):
    """Locate the Gridmere window without changing focus: {'hwnd', 'title', 'output'}."""
    enable_dpi_awareness()
    user32, _, kernel32 = _api()
    fg = user32.GetForegroundWindow()
    candidates = []

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return 1
        title = _window_title(user32, hwnd)
        if not title:
            return 1
        exe = _process_image(user32, kernel32, hwnd)
        sc = score_window(title, exe, is_foreground=(hwnd == fg))
        if sc:
            candidates.append((sc, hwnd, title))
        return 1

    user32.EnumWindows(_ENUM_WINDOWS_PROC(callback), 0)
    if not candidates:
        if log:
            log('Gridmere window not found. Start the game first.')
        return None
    _, hwnd, title = max(candidates, key=lambda item: item[0])
    return {'hwnd': hwnd, 'title': title, 'output': _monitor_name(user32, hwnd)}


def _force_foreground(hwnd):
    user32, _, kernel32 = _api()
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    fg = user32.GetForegroundWindow()
    if fg == hwnd:
        return True
    cur_tid = kernel32.GetCurrentThreadId()
    fg_tid = user32.GetWindowThreadProcessId(fg, None) if fg else 0
    attached = False
    if fg_tid and fg_tid != cur_tid:
        attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, 1))
    try:
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
    finally:
        if attached:
            user32.AttachThreadInput(cur_tid, fg_tid, 0)
    return ok


def focus_game(log=None):
    """Find and focus the Gridmere window; returns {'hwnd', 'title', 'output'} or None."""
    game = find_game(log)
    if game is None:
        return None
    _force_foreground(game['hwnd'])
    return game


def bring_game_to(log=None):
    """Bring Gridmere to the foreground for a Quick check and return what send_game_back needs."""
    user32, _, _ = _api()
    prev = user32.GetForegroundWindow()
    game = focus_game(log)
    if game is None:
        return None
    flash_window(game['hwnd'])
    return {'hwnd': game['hwnd'], 'prev': prev, 'output': game['output']}


def send_game_back(saved, log=None):
    """Return focus to the window that was active before bring_game_to()."""
    if not saved:
        return
    user32, _, _ = _api()
    prev = saved.get('prev')
    if prev and prev != saved.get('hwnd') and user32.IsWindow(prev):
        _force_foreground(prev)


def flash_window(hwnd):
    if not IS_WINDOWS or not hwnd:
        return
    try:
        user32, _, _ = _api()
        info = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), hwnd, FLASHW_ALL | FLASHW_TIMERNOFG, 5, 0)
        user32.FlashWindowEx(ctypes.byref(info))
    except OSError:
        pass


def notify(message, urgent=False):
    if not IS_WINDOWS:
        return
    try:
        user32, _, _ = _api()
        if urgent:
            user32.MessageBeep(MB_ICONEXCLAMATION)
    except OSError:
        pass


def f8_down():
    """Return True while F8 is held down globally on Windows."""
    if not IS_WINDOWS:
        return False
    try:
        user32, _, _ = _api()
        return bool(user32.GetAsyncKeyState(VK_F8) & 0x8000)
    except OSError:
        return False


class Win32KeepAwake:
    """Prevent Windows sleep/display idle while fishing; matches Popen.terminate()."""

    def __init__(self):
        self.active = False
        if IS_WINDOWS:
            try:
                _, _, kernel32 = _api()
                kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED)
                self.active = True
            except OSError:
                pass

    def terminate(self):
        if self.active:
            try:
                _, _, kernel32 = _api()
                kernel32.SetThreadExecutionState(ES_CONTINUOUS)
            except OSError:
                pass
            self.active = False


class Win32Capture:
    """Fast GDI client-area screen capture with reusable DIBSection buffer."""

    def __init__(self, hwnd, background=False):
        enable_dpi_awareness()
        self.user32, self.gdi32, _ = _api()
        self.hwnd = hwnd
        self.background = background
        self.lock = threading.RLock()
        self.mem_dc = None
        self.hbmp = None
        self.old_obj = None
        self.bits = ctypes.c_void_p()
        self.width = 0
        self.height = 0
        self.closed = False

    def _ensure_surface(self, src_dc, width, height):
        if self.mem_dc and self.hbmp and self.width == width and self.height == height:
            return
        self._release_surface()
        mem_dc = self.gdi32.CreateCompatibleDC(src_dc)
        if not mem_dc:
            raise RuntimeError('CreateCompatibleDC failed')
        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = width
        bmi.bmiHeader.biHeight = -height  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = BI_RGB
        bits = ctypes.c_void_p()
        hbmp = self.gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), DIB_RGB_COLORS,
                                           ctypes.byref(bits), None, 0)
        if not hbmp or not bits.value:
            self.gdi32.DeleteDC(mem_dc)
            raise RuntimeError('CreateDIBSection failed')
        old_obj = self.gdi32.SelectObject(mem_dc, hbmp)
        self.mem_dc, self.hbmp, self.old_obj = mem_dc, hbmp, old_obj
        self.bits, self.width, self.height = bits, width, height

    def _release_surface(self):
        if self.mem_dc:
            if self.old_obj:
                self.gdi32.SelectObject(self.mem_dc, self.old_obj)
                self.old_obj = None
            if self.hbmp:
                self.gdi32.DeleteObject(self.hbmp)
                self.hbmp = None
            self.gdi32.DeleteDC(self.mem_dc)
            self.mem_dc = None
        self.bits = ctypes.c_void_p()
        self.width = self.height = 0

    def grab(self):
        with self.lock:
            if self.closed:
                raise RuntimeError('Win32 capture is closed')
            cx, cy, cw, ch = client_rect(self.hwnd)
            screen_dc = self.user32.GetDC(None)
            if not screen_dc:
                raise RuntimeError('GetDC failed')
            try:
                if self.background:
                    wrect = _RECT()
                    if not self.user32.GetWindowRect(self.hwnd, ctypes.byref(wrect)):
                        raise RuntimeError('GetWindowRect failed')
                    ww = max(1, wrect.right - wrect.left)
                    wh = max(1, wrect.bottom - wrect.top)
                    self._ensure_surface(screen_dc, ww, wh)
                    if not self.user32.PrintWindow(self.hwnd, self.mem_dc, PW_RENDERFULLCONTENT):
                        raise RuntimeError('PrintWindow failed')
                    full = dib_to_bgr(self.bits.value, ww, wh)
                    ox, oy = max(0, cx - wrect.left), max(0, cy - wrect.top)
                    return np.ascontiguousarray(full[oy:oy + ch, ox:ox + cw])
                self._ensure_surface(screen_dc, cw, ch)
                if not self.gdi32.BitBlt(self.mem_dc, 0, 0, cw, ch, screen_dc, cx, cy, SRCCOPY):
                    raise RuntimeError('BitBlt capture failed')
                return dib_to_bgr(self.bits.value, cw, ch)
            finally:
                self.user32.ReleaseDC(None, screen_dc)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        with self.lock:
            self.closed = True
            self._release_surface()

    def __del__(self):
        self.close()


class Win32IO:
    """Keyboard and mouse input via Win32 SendInput with hardware scan codes."""

    def __init__(self, log, hwnd):
        enable_dpi_awareness()
        self.user32, _, _ = _api()
        self.log = log
        self.hwnd = hwnd
        self.lock = threading.RLock()
        self.held = set()
        self.button = False
        self.closed = False

    def _send(self, inp):
        sent = self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
        if sent != 1:
            err = ctypes.get_last_error()
            raise RuntimeError(f'SendInput failed (Win32 error {err}) — try running as the same privilege level as Gridmere.')

    def _key(self, key, down):
        vk = vk_code(key)
        with self.lock:
            if self.closed:
                if down:
                    raise RuntimeError('Win32 input is closed')
                return
            if (vk in self.held) == down:
                return
            scan = self.user32.MapVirtualKeyW(vk, 0)
            flags = 0 if down else KEYEVENTF_KEYUP
            if vk in EXTENDED_VKS:
                flags |= KEYEVENTF_EXTENDEDKEY
            if scan:
                flags |= KEYEVENTF_SCANCODE
            inp = _INPUT(type=INPUT_KEYBOARD)
            inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
            self._send(inp)
            (self.held.add if down else self.held.discard)(vk)

    def key_down(self, key):
        self._key(key, True)

    def key_up(self, key):
        self._key(key, False)

    def tap(self, key, seconds=0.08):
        self._key(key, True)
        try:
            time.sleep(seconds)
        finally:
            self._key(key, False)

    def move_to(self, x, y):
        """Move pointer to (x, y) in the game window's client pixels."""
        with self.lock:
            if self.closed:
                raise RuntimeError('Win32 input is closed')
            cx, cy, _, _ = client_rect(self.hwnd)
            vx = self.user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
            vy = self.user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
            vw = self.user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
            vh = self.user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
            nx, ny = normalize_pointer(cx + x, cy + y, vx, vy, vw, vh)
            inp = _INPUT(type=INPUT_MOUSE)
            inp.union.mi = _MOUSEINPUT(
                dx=nx, dy=ny, mouseData=0,
                dwFlags=MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
                time=0, dwExtraInfo=0,
            )
            self._send(inp)

    def _mouse(self, down):
        with self.lock:
            if self.closed or self.button == down:
                return
            inp = _INPUT(type=INPUT_MOUSE)
            inp.union.mi = _MOUSEINPUT(
                dx=0, dy=0, mouseData=0,
                dwFlags=MOUSEEVENTF_LEFTDOWN if down else MOUSEEVENTF_LEFTUP,
                time=0, dwExtraInfo=0,
            )
            self._send(inp)
            self.button = down

    def click(self, seconds=0.08):
        self._mouse(True)
        try:
            time.sleep(seconds)
        finally:
            self._mouse(False)

    def close(self):
        with self.lock:
            if self.closed:
                return
            for vk in list(self.held):
                try:
                    scan = self.user32.MapVirtualKeyW(vk, 0)
                    flags = KEYEVENTF_KEYUP | (KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0)
                    if scan:
                        flags |= KEYEVENTF_SCANCODE
                    inp = _INPUT(type=INPUT_KEYBOARD)
                    inp.union.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
                    self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
                except OSError:
                    pass
            self.held.clear()
            if self.button:
                try:
                    inp = _INPUT(type=INPUT_MOUSE)
                    inp.union.mi = _MOUSEINPUT(dwFlags=MOUSEEVENTF_LEFTUP)
                    self.user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))
                except OSError:
                    pass
                self.button = False
            self.closed = True

    def __del__(self):
        self.close()
