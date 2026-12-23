"""Background input through XTEST on the game's own X server.

run_game.sh starts Gridmere inside a private fullscreen Xwayland (display :5).
Nothing else lives on that server, so once this module points X focus at the
game with XSetInputFocus, the game keeps it whatever niri focuses. (On the
shared xwayland-satellite display :0 that does not work: Wine drops keys as
soon as niri focuses another window.)
"""
import os
import ctypes
import subprocess
import threading
import time

import numpy as np

KEYSYMS = {'space': 0x20, ' ': 0x20, 'left': 0xff51, 'right': 0xff53, 'up': 0xff52,
           'down': 0xff54, 'enter': 0xff0d, 'esc': 0xff1b,
           'ctrl': 0xffe3, 'backspace': 0xff08}


def keysym(key):
    key = str(key).lower()
    if key in KEYSYMS:
        return KEYSYMS[key]
    if len(key) == 1 and key.isalnum():
        return ord(key)
    raise ValueError(f"Unsupported key '{key}'")


def _xdotool(display, *args, check=False):
    env = dict(os.environ, DISPLAY=display)
    return subprocess.run(['xdotool', *args], capture_output=True, text=True, timeout=3,
                          env=env, check=check).stdout


def game_geometry(display):
    """(window_id, x, y, width, height) of the Gridmere window on `display`."""
    ids = _xdotool(display, 'search', '--name', '^Gridmere$').split()
    if not ids:
        raise RuntimeError(f'Gridmere window not found on X display {display}. '
                           'Start the game with run_game.sh.')
    out = _xdotool(display, 'getwindowgeometry', '--shell', ids[0], check=True)
    values = dict(line.split('=', 1) for line in out.split())
    return int(values['WINDOW']), int(values['X']), int(values['Y']), int(values['WIDTH']), int(values['HEIGHT'])


class X11IO:
    def __init__(self, log, window=None, display=None):
        self.log = log
        self.window = window  # X window to give X focus before each input
        self.lock = threading.RLock()
        self.held = set()
        self.button = False
        try:
            self.xlib = ctypes.CDLL('libX11.so.6')
            self.xtst = ctypes.CDLL('libXtst.so.6')
        except OSError as exc:
            raise RuntimeError('Background input needs libX11 and libXtst.') from exc
        x, t = self.xlib, self.xtst
        x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [ctypes.c_char_p], ctypes.c_void_p
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XKeysymToKeycode.argtypes, x.XKeysymToKeycode.restype = [ctypes.c_void_p, ctypes.c_ulong], ctypes.c_ubyte
        x.XFlush.argtypes = [ctypes.c_void_p]
        x.XGetInputFocus.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int)]
        x.XSetInputFocus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        t.XTestFakeMotionEvent.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong]
        self.display = x.XOpenDisplay(display.encode() if display else None)
        if not self.display:
            raise RuntimeError(f'Cannot open X display {display}; is the game running via run_game.sh?')

    def _focus_game(self):
        if not self.window:
            return
        focus, revert = ctypes.c_ulong(), ctypes.c_int()
        self.xlib.XGetInputFocus(self.display, ctypes.byref(focus), ctypes.byref(revert))
        if focus.value != self.window:
            self.xlib.XSetInputFocus(self.display, self.window, 2, 0)  # RevertToParent, CurrentTime
            self.xlib.XFlush(self.display)

    def _key(self, key, down):
        with self.lock:
            if not self.display:
                if down:
                    raise RuntimeError('X11 input connection is closed')
                return
            if down:
                self._focus_game()
            code = self.xlib.XKeysymToKeycode(self.display, keysym(key))
            if not code:
                raise RuntimeError(f"Key '{key}' has no keycode on this keyboard map")
            if (code in self.held) == down:
                return
            self.xtst.XTestFakeKeyEvent(self.display, code, int(down), 0)
            self.xlib.XFlush(self.display)
            (self.held.add if down else self.held.discard)(code)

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
        with self.lock:
            self._focus_game()
            self.xtst.XTestFakeMotionEvent(self.display, -1, int(x), int(y), 0)
            self.xlib.XFlush(self.display)

    def _mouse(self, down):
        with self.lock:
            if not self.display or self.button == down:
                return
            self.xtst.XTestFakeButtonEvent(self.display, 1, int(down), 0)
            self.xlib.XFlush(self.display)
            self.button = down

    def click(self, seconds=0.08):
        self._mouse(True)
        try:
            time.sleep(seconds)
        finally:
            self._mouse(False)

    def close(self):
        with self.lock:
            if not self.display:
                return
            for code in list(self.held):
                self.xtst.XTestFakeKeyEvent(self.display, code, 0, 0)
            if self.button:
                self.xtst.XTestFakeButtonEvent(self.display, 1, 0, 0)
            self.xlib.XFlush(self.display)
            self.xlib.XCloseDisplay(self.display)
            self.display = None

    def __del__(self):
        self.close()


class _XImage(ctypes.Structure):
    _fields_ = [
        ('width', ctypes.c_int), ('height', ctypes.c_int),
        ('xoffset', ctypes.c_int), ('format', ctypes.c_int),
        ('data', ctypes.c_void_p), ('byte_order', ctypes.c_int),
        ('bitmap_unit', ctypes.c_int), ('bitmap_bit_order', ctypes.c_int),
        ('bitmap_pad', ctypes.c_int), ('depth', ctypes.c_int),
        ('bytes_per_line', ctypes.c_int), ('bits_per_pixel', ctypes.c_int),
        ('red_mask', ctypes.c_ulong), ('green_mask', ctypes.c_ulong),
        ('blue_mask', ctypes.c_ulong),
    ]


class _XShmSegmentInfo(ctypes.Structure):
    _fields_ = [
        ('shmseg', ctypes.c_ulong),
        ('shmid', ctypes.c_int),
        ('shmaddr', ctypes.c_void_p),
        ('readOnly', ctypes.c_int),
    ]


def _ximage_to_bgr(img):
    """Copy a 32-bpp XImage buffer into a contiguous BGR uint8 array."""
    if not img.data or img.width <= 0 or img.height <= 0 or img.bits_per_pixel != 32:
        raise RuntimeError(f'Unsupported X11 image format ({img.width}x{img.height}, {img.bits_per_pixel} bpp)')
    size = img.bytes_per_line * img.height
    buf = (ctypes.c_ubyte * size).from_address(img.data)
    rows = np.ndarray((img.height, img.bytes_per_line), dtype=np.uint8, buffer=buf)
    pixels = rows[:, :img.width * 4].reshape(img.height, img.width, 4)
    if img.blue_mask == 0xff and img.green_mask == 0xff00 and img.red_mask == 0xff0000:
        return np.ascontiguousarray(pixels[:, :, :3])
    if img.red_mask == 0xff and img.green_mask == 0xff00 and img.blue_mask == 0xff0000:
        return np.ascontiguousarray(pixels[:, :, 2::-1])
    raise RuntimeError(f'Unsupported X11 RGB masks: 0x{img.red_mask:x}/0x{img.green_mask:x}/0x{img.blue_mask:x}')


class X11Capture:
    """Capture the Gridmere window directly from its private X11 server (e.g. :5).

    Reads the X11 root framebuffer via MIT-SHM (falling back to XGetImage), so
    capture keeps working regardless of which Wayland monitor or workspace the
    Xwayland window is on, even when hidden behind other windows.
    """

    def __init__(self, display=':5', window=None):
        self.lock = threading.RLock()
        self.display = None
        self.ximg = None
        self.shminfo = None
        self.shm_attached = False
        self.xext = None
        self.libc = None
        try:
            self.xlib = ctypes.CDLL('libX11.so.6')
        except OSError as exc:
            raise RuntimeError('X11 capture needs libX11.') from exc
        x = self.xlib
        x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [ctypes.c_char_p], ctypes.c_void_p
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XDefaultScreen.argtypes, x.XDefaultScreen.restype = [ctypes.c_void_p], ctypes.c_int
        x.XDefaultVisual.argtypes, x.XDefaultVisual.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_void_p
        x.XDefaultDepth.argtypes, x.XDefaultDepth.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_int
        x.XDefaultRootWindow.argtypes, x.XDefaultRootWindow.restype = [ctypes.c_void_p], ctypes.c_ulong
        x.XDisplayWidth.argtypes, x.XDisplayWidth.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_int
        x.XDisplayHeight.argtypes, x.XDisplayHeight.restype = [ctypes.c_void_p, ctypes.c_int], ctypes.c_int
        x.XGetImage.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                ctypes.c_uint, ctypes.c_uint, ctypes.c_ulong, ctypes.c_int]
        x.XGetImage.restype = ctypes.POINTER(_XImage)
        x.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]
        x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]

        self.display = x.XOpenDisplay(display.encode() if display else None)
        if not self.display:
            raise RuntimeError(f'Cannot open X display {display}; is the game running via run_game.sh?')
        self.screen = x.XDefaultScreen(self.display)
        self.root = x.XDefaultRootWindow(self.display)
        sw = x.XDisplayWidth(self.display, self.screen)
        sh = x.XDisplayHeight(self.display, self.screen)
        if window is None:
            _, wx, wy, ww, wh = game_geometry(display)
        else:
            wx, wy, ww, wh = window
        self.x = max(0, min(int(wx), max(sw - 1, 0)))
        self.y = max(0, min(int(wy), max(sh - 1, 0)))
        self.width = max(1, min(int(ww), sw - self.x))
        self.height = max(1, min(int(wh), sh - self.y))
        self._init_shm()

    def _init_shm(self):
        try:
            xext = ctypes.CDLL('libXext.so.6')
            libc = ctypes.CDLL('libc.so.6')
        except OSError:
            return
        xext.XShmQueryExtension.argtypes, xext.XShmQueryExtension.restype = [ctypes.c_void_p], ctypes.c_int
        if not xext.XShmQueryExtension(self.display):
            return
        xext.XShmCreateImage.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
            ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo), ctypes.c_uint, ctypes.c_uint,
        ]
        xext.XShmCreateImage.restype = ctypes.POINTER(_XImage)
        xext.XShmAttach.argtypes, xext.XShmAttach.restype = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)], ctypes.c_int
        xext.XShmDetach.argtypes, xext.XShmDetach.restype = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)], ctypes.c_int
        xext.XShmGetImage.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XImage), ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
        ]
        xext.XShmGetImage.restype = ctypes.c_int
        libc.shmget.argtypes, libc.shmget.restype = [ctypes.c_int, ctypes.c_size_t, ctypes.c_int], ctypes.c_int
        libc.shmat.argtypes, libc.shmat.restype = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int], ctypes.c_void_p
        libc.shmdt.argtypes, libc.shmdt.restype = [ctypes.c_void_p], ctypes.c_int
        libc.shmctl.argtypes, libc.shmctl.restype = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p], ctypes.c_int

        shminfo = _XShmSegmentInfo()
        vis = self.xlib.XDefaultVisual(self.display, self.screen)
        depth = self.xlib.XDefaultDepth(self.display, self.screen)
        ximg = xext.XShmCreateImage(self.display, vis, depth, 2, None, ctypes.byref(shminfo),
                                    self.width, self.height)
        if not ximg:
            return
        size = ximg.contents.bytes_per_line * ximg.contents.height
        shmid = libc.shmget(0, size, 0o1600)
        if shmid < 0:
            self.xlib.XDestroyImage(ximg)
            return
        addr = libc.shmat(shmid, None, 0)
        if not addr or addr == ctypes.c_void_p(-1).value:
            libc.shmctl(shmid, 0, None)
            self.xlib.XDestroyImage(ximg)
            return
        shminfo.shmid = shmid
        shminfo.shmaddr = addr
        shminfo.readOnly = 0
        ximg.contents.data = addr
        if not xext.XShmAttach(self.display, ctypes.byref(shminfo)):
            libc.shmdt(addr)
            libc.shmctl(shmid, 0, None)
            ximg.contents.data = None
            self.xlib.XDestroyImage(ximg)
            return
        self.xlib.XSync(self.display, 0)
        libc.shmctl(shmid, 0, None)  # auto-reclaim once detached or process exits
        self.xext, self.libc = xext, libc
        self.ximg, self.shminfo, self.shm_attached = ximg, shminfo, True

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def grab(self):
        with self.lock:
            if not self.display:
                raise RuntimeError('X11 capture connection is closed')
            if self.shm_attached:
                if not self.xext.XShmGetImage(self.display, self.root, self.ximg,
                                              self.x, self.y, 0xFFFFFFFF):
                    raise RuntimeError('XShmGetImage failed on the game X display')
                return _ximage_to_bgr(self.ximg.contents)
            ximg = self.xlib.XGetImage(self.display, self.root, self.x, self.y,
                                       self.width, self.height, 0xFFFFFFFF, 2)
            if not ximg:
                raise RuntimeError('XGetImage failed on the game X display')
            try:
                return _ximage_to_bgr(ximg.contents)
            finally:
                self.xlib.XDestroyImage(ximg)

    def close(self):
        with self.lock:
            if not self.display:
                return
            if self.shm_attached:
                self.xext.XShmDetach(self.display, ctypes.byref(self.shminfo))
                self.xlib.XSync(self.display, 0)
                self.shm_attached = False
            if self.ximg:
                if self.shminfo:
                    self.ximg.contents.data = None
                self.xlib.XDestroyImage(self.ximg)
                self.ximg = None
            if self.shminfo and self.shminfo.shmaddr:
                self.libc.shmdt(self.shminfo.shmaddr)
                self.shminfo.shmaddr = None
            self.xlib.XCloseDisplay(self.display)
            self.display = None

    def __del__(self):
        self.close()


def init_threads():
    """Enable Xlib thread safety; must run before Tk opens its own X connection."""
    try:
        lib = ctypes.CDLL('libX11.so.6')
    except OSError:
        return
    lib.XInitThreads.restype = ctypes.c_int
    lib.XInitThreads()
