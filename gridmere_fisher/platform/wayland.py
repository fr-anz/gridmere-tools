"""Native niri/wlroots capture, keyboard and pointer input (bridge adapted from MAW Fisher)."""
import ctypes
import threading
import time

import numpy as np

from native.build import build as build_bridge


class FrameInfo(ctypes.Structure):
    _fields_ = [('pixels', ctypes.c_void_p), ('width', ctypes.c_uint32),
                ('height', ctypes.c_uint32), ('stride', ctypes.c_uint32),
                ('format', ctypes.c_uint32), ('flags', ctypes.c_uint32)]


_build_lock = threading.Lock()


def load_bridge():
    with _build_lock:
        lib = ctypes.CDLL(str(build_bridge()))
    lib.maw_open.argtypes, lib.maw_open.restype = [ctypes.c_int], ctypes.c_void_p
    lib.maw_close.argtypes, lib.maw_close.restype = [ctypes.c_void_p], None
    lib.maw_error.argtypes, lib.maw_error.restype = [ctypes.c_void_p], ctypes.c_char_p
    lib.maw_output_count.argtypes, lib.maw_output_count.restype = [ctypes.c_void_p], ctypes.c_int
    lib.maw_keyboard_available.argtypes, lib.maw_keyboard_available.restype = [ctypes.c_void_p], ctypes.c_int
    lib.maw_mouse_available.argtypes, lib.maw_mouse_available.restype = [ctypes.c_void_p], ctypes.c_int
    lib.maw_output_name.argtypes, lib.maw_output_name.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_char_p
    lib.maw_output_dimension.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    lib.maw_output_dimension.restype = ctypes.c_int
    lib.maw_capture.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(FrameInfo)]
    lib.maw_capture.restype = ctypes.c_int
    lib.maw_key.argtypes, lib.maw_key.restype = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int], ctypes.c_int
    lib.maw_button.argtypes, lib.maw_button.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_int
    lib.maw_move_absolute.argtypes = [ctypes.c_void_p] + [ctypes.c_uint32] * 4
    lib.maw_move_absolute.restype = ctypes.c_int
    return lib


class Connection:
    def __init__(self, capture=False):
        self.lock = threading.RLock()
        self.handle = None
        self.lib = load_bridge()
        self.handle = self.lib.maw_open(capture)
        if not self.handle:
            raise RuntimeError(self.lib.maw_error(None).decode(errors='replace'))

    def error(self):
        return RuntimeError(self.lib.maw_error(self.handle).decode(errors='replace'))

    def close(self):
        with self.lock:
            if self.handle:
                self.lib.maw_close(self.handle)
                self.handle = None

    def __del__(self):
        self.close()


def bgr_frame(info):
    """View shared-memory pixels with their stride, format and vertical orientation."""
    if not info.pixels or not info.width or not info.height or info.stride < info.width * 4:
        raise RuntimeError('Invalid native capture frame')
    memory = (ctypes.c_ubyte * (info.stride * info.height)).from_address(info.pixels)
    rows = np.ndarray((info.height, info.stride), dtype=np.uint8, buffer=memory)
    pixels = rows[:, :info.width * 4].reshape(info.height, info.width, 4)
    if info.flags & 1:
        pixels = pixels[::-1]
    if info.format in (0, 1):  # ARGB8888 / XRGB8888 in little-endian memory
        return pixels[:, :, :3]
    if info.format in (0x34324241, 0x34324258):  # ABGR8888 / XBGR8888
        return pixels[:, :, 2::-1]
    if info.format in (0x30335241, 0x30335258, 0x30334241, 0x30334258):
        words = np.ascontiguousarray(pixels).view('<u4').reshape(info.height, info.width)
        low = ((words & 1023) * 255 // 1023).astype(np.uint8)
        mid = (((words >> 10) & 1023) * 255 // 1023).astype(np.uint8)
        high = (((words >> 20) & 1023) * 255 // 1023).astype(np.uint8)
        return np.stack((low, mid, high) if info.format in (0x30335241, 0x30335258)
                        else (high, mid, low), axis=2)
    raise RuntimeError(f'Unsupported Wayland screen pixel format: 0x{info.format:08x}')


class WaylandCapture(Connection):
    def __init__(self):
        super().__init__(capture=True)
        self.keyboard_available = bool(self.lib.maw_keyboard_available(self.handle))
        self.mouse_available = bool(self.lib.maw_mouse_available(self.handle))
        self.monitors = [{}]  # MSS-compatible index: monitors[1:] are actual outputs.
        for index in range(self.lib.maw_output_count(self.handle)):
            width = self.lib.maw_output_dimension(self.handle, index, 0)
            height = self.lib.maw_output_dimension(self.handle, index, 1)
            if width and height:
                self.monitors.append({'left': 0, 'top': 0, 'width': width, 'height': height,
                                      'output': index, 'name': self.lib.maw_output_name(
                                          self.handle, index).decode(errors='replace')})
        if len(self.monitors) == 1:
            self.close()
            raise RuntimeError('No active Wayland monitors were found')

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def grab(self, region):
        with self.lock:
            if not self.handle:
                raise RuntimeError('Screen capture connection is closed')
            info = FrameInfo()
            index = region.get('output', 0)
            if self.lib.maw_capture(self.handle, index, ctypes.byref(info)) < 0:
                raise self.error()
            frame = bgr_frame(info)
            if any(region is monitor for monitor in self.monitors[1:]):
                region.update(width=info.width, height=info.height)
                return np.ascontiguousarray(frame)
            x, y, width, height = (int(region[k]) for k in ('left', 'top', 'width', 'height'))
            if width <= 0 or height <= 0 or width * height > 64 * 1024 * 1024:
                raise RuntimeError('Invalid fishing panel crop dimensions')
            x0, y0 = max(x, 0), max(y, 0)
            x1, y1 = min(x + width, info.width), min(y + height, info.height)
            if x0 >= x1 or y0 >= y1:
                raise RuntimeError('The requested fishing panel region lies entirely outside this output')
            if (x0, y0, x1, y1) == (x, y, x + width, y + height):
                return np.ascontiguousarray(frame[y:y + height, x:x + width])
            # Keep the reference coordinates intact when only the outer margins
            # cross an output edge. Clipping and resizing would move the bars.
            crop = np.zeros((height, width, 3), dtype=np.uint8)
            crop[y0 - y:y1 - y, x0 - x:x1 - x] = frame[y0:y1, x0:x1]
            return crop


# Linux evdev scan codes, matching the uploaded US keymap (no X11 +8 offset).
KEYCODES = dict(zip('1234567890', range(2, 12)))
KEYCODES.update(zip('qwertyuiop', range(16, 26)))
KEYCODES.update(zip('asdfghjkl', range(30, 39)))
KEYCODES.update(zip('zxcvbnm', range(44, 51)))
KEYCODES.update({' ': 57, 'space': 57, 'left': 105, 'right': 106, 'esc': 1, 'enter': 28,
                 'ctrl': 29, 'backspace': 14})


class WaylandIO(Connection):
    def __init__(self, log):
        self.log = log
        super().__init__()
        if not self.lib.maw_keyboard_available(self.handle):
            self.close()
            raise RuntimeError('The compositor does not expose native virtual-keyboard input')

    def _post(self, key, down):
        code = KEYCODES.get(str(key).lower())
        if code is None:
            self.log(f"Unsupported key '{key}' - use a letter, digit or space")
            return
        with self.lock:
            if not self.handle:
                if not down:
                    return  # close() already released every held key.
                raise RuntimeError('Keyboard connection is closed')
            if self.lib.maw_key(self.handle, code, down) < 0:
                raise self.error()

    def f8_down(self):
        # Wayland does not expose global key polling; use the app's F8 binding,
        # Stop button or a compositor binding to `maw_fisher.py --toggle`.
        return False

    def _mouse(self, down):
        with self.lock:
            if not self.handle:
                if not down:
                    return
                raise RuntimeError('Mouse input connection is closed')
            if self.lib.maw_button(self.handle, down) < 0:
                raise self.error()

    def move_to(self, x, y, width, height):
        """Warp the pointer to (x, y) in compositor layout space of the given total size."""
        with self.lock:
            if not self.handle:
                raise RuntimeError('Mouse input connection is closed')
            if self.lib.maw_move_absolute(self.handle, int(x), int(y), int(width), int(height)) < 0:
                raise self.error()

    def key_down(self, key):
        self._post(key, True)

    def key_up(self, key):
        self._post(key, False)

    def tap(self, key, seconds=0.06):
        self._post(key, True)
        try:
            time.sleep(seconds)
        finally:
            self._post(key, False)

    def click(self, seconds=0.05):
        self._mouse(True)
        try:
            time.sleep(seconds)
        finally:
            self._mouse(False)

