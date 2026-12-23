#!/usr/bin/env python3
"""Cross-platform Tkinter window for Gridmere Fisher (Windows default, Linux fallback).

Drives gridmere_fisher/runner.py over JSON lines using the exact same protocol as gridmere_fisher/ui/gtk.py.
"""
import base64
import json
import os
from pathlib import Path
import queue
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

from gridmere_fisher.config import (CONTROL_PORT_FILE, CONTROL_SOCKET, IS_WINDOWS,
                       SETTINGS, Lifetime, format_range, load_cfg, parse_range,
                       resource_dir, runner_command, save_cfg, subprocess_kwargs)

PALETTE = {
    'bg': '#1c1c22',
    'card': '#26262f',
    'border': '#343440',
    'input': '#1e1e26',
    'input_err': '#4b232a',
    'text': '#ececf2',
    'muted': '#9494a6',
    'accent': '#3584e4',
    'accent_hover': '#4a94ec',
    'green': '#35d07f',
    'red': '#ff6b78',
    'red_bg': '#c63b47',
    'amber': '#ffb547',
    'blue': '#3db8ff',
    'gold': '#f6c945',
    'time': '#6b7690',
    'btn': '#32323e',
    'btn_hover': '#3e3e4d',
}

MODES = {
    'cast': ('Casting', 'accent'),
    'wait': ('Waiting for a bite', 'accent'),
    'bite': ('Bite!', 'amber'),
    'minigame': ('Reeling in', 'green'),
    'result': ('Checking the catch', 'accent'),
    'dialog': ('Collecting the catch', 'green'),
    'paused': ('Quick check — answer it', 'red'),
    'session_paused': ('Session paused', 'amber'),
    'starting': ('Starting…', 'accent'),
}

FONT_UI = 'Segoe UI' if IS_WINDOWS else 'Sans'
FONT_MONO = 'Consolas' if IS_WINDOWS else 'Monospace'


def fmt_int(value, sign=False):
    if value is None:
        return '—'
    return f'{value:+,}' if sign else f'{value:,}'


def fmt_duration(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


def _load_preview_photo(path, max_w=1280, max_h=720):
    """Load and downscale a capture PNG into a Tk PhotoImage and return (photo, scale)."""
    raw_bytes = Path(path).read_bytes()
    try:
        import cv2
        import numpy as np
        img = cv2.imdecode(np.frombuffer(raw_bytes, np.uint8), cv2.IMREAD_COLOR)
        if img is not None:
            h, w = img.shape[:2]
            scale = min(1.0, max_w / max(w, 1), max_h / max(h, 1))
            if scale < 1.0:
                nw, nh = max(1, round(w * scale)), max(1, round(h * scale))
                img = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA)
            ok, encoded = cv2.imencode('.png', img)
            if ok:
                photo = tk.PhotoImage(data=base64.b64encode(encoded.tobytes()).decode('ascii'))
                return photo, scale
    except Exception:
        pass
    photo = tk.PhotoImage(data=base64.b64encode(raw_bytes).decode('ascii'))
    w, h = photo.width(), photo.height()
    scale = min(1.0, max_w / max(w, 1), max_h / max(h, 1))
    if scale < 1.0:
        step = max(2, int(round(1.0 / scale)))
        photo = photo.subsample(step, step)
        scale = 1.0 / step
    return photo, scale


class MacroProcess:
    """The gridmere_fisher/runner.py child process communicating over UTF-8 JSON lines."""

    def __init__(self, inbox):
        self.inbox = inbox
        self.proc = None

    def ensure(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(
            runner_command(),
            cwd=resource_dir(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding='utf-8',
            errors='replace',
            bufsize=1,
            **subprocess_kwargs(),
        )
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            self.inbox.put(msg)
        self.inbox.put({'type': 'exited', 'code': proc.wait()})

    def send(self, **msg):
        self.ensure()
        try:
            self.proc.stdin.write(json.dumps(msg) + '\n')
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            self.proc = None

    def close(self):
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=4)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()


class StatCard(tk.Frame):
    def __init__(self, parent, caption, colour=None):
        super().__init__(parent, bg=PALETTE['card'], highlightthickness=1,
                         highlightbackground=PALETTE['border'], padx=14, pady=12)
        tk.Label(self, text=caption.upper(), bg=PALETTE['card'], fg=PALETTE['muted'],
                 font=(FONT_UI, 8, 'bold'), anchor='w').pack(fill='x')
        self.value = tk.Label(self, text='—', bg=PALETTE['card'],
                              fg=PALETTE.get(colour, PALETTE['text']),
                              font=(FONT_UI, 20, 'bold'), anchor='w')
        self.value.pack(fill='x', pady=(2, 0))
        self.sub = tk.Label(self, text=' ', bg=PALETTE['card'], fg=PALETTE['muted'],
                            font=(FONT_UI, 8), anchor='w')
        self.sub.pack(fill='x')

    def set(self, value, sub=' '):
        self.value.config(text=value)
        self.sub.config(text=sub or ' ')


class CastPicker(tk.Toplevel):
    """Modal displaying a capture of the game; clicking picks the cast spot."""

    def __init__(self, parent, path, current, on_pick):
        super().__init__(parent)
        self.title('Pick the cast spot')
        self.configure(bg=PALETTE['bg'])
        self.transient(parent)
        self.grab_set()
        self.resizable(False, False)
        self.on_pick = on_pick

        self.photo, self.scale = _load_preview_photo(path)
        w, h = self.photo.width(), self.photo.height()
        canvas = tk.Canvas(self, width=w, height=h, bg='#000000', highlightthickness=0, cursor='crosshair')
        canvas.pack()
        canvas.create_image(0, 0, anchor='nw', image=self.photo)
        if current:
            cx, cy = current[0] * self.scale, current[1] * self.scale
            r = 12 * self.scale
            canvas.create_oval(cx - r, cy - r, cx + r, cy + r, outline='#ffd933', width=3)
        canvas.bind('<Button-1>', self._clicked)

        tk.Label(self, text='Click the water where you cast.  Esc cancels.',
                 bg=PALETTE['bg'], fg=PALETTE['muted'], font=(FONT_UI, 9), pady=8).pack()
        self.bind('<Escape>', lambda _e: self.destroy())
        self.focus_force()
        if IS_WINDOWS:
            self.update_idletasks()
            from gridmere_fisher.platform import win32
            win32.set_dark_titlebar(self.winfo_id())

    def _clicked(self, event):
        self.on_pick([round(event.x / self.scale), round(event.y / self.scale)])
        self.destroy()


class FisherWindow:
    def __init__(self, root):
        self.root = root
        self.root.title('Gridmere Fisher')
        self.root.geometry('840x880')
        self.root.minsize(680, 680)
        self.root.configure(bg=PALETTE['bg'])

        self.cfg = load_cfg()
        self.lifetime = Lifetime()
        self.running = False
        self.session_paused = False
        self.pause_pending = None
        self.save_after = None
        self.toast_after = None
        self._f8_was_down = False
        self._last_toggle = 0.0
        self.server = None

        self.inbox = queue.Queue()
        self.macro = MacroProcess(self.inbox)

        self._setup_style()
        self._build_layout()
        self._show_cast()
        self._show_lifetime()

        self.root.bind('<F8>', lambda _e: self._debounced_toggle())
        self.root.protocol('WM_DELETE_WINDOW', self._on_close)

        if IS_WINDOWS:
            self.root.update_idletasks()
            from gridmere_fisher.platform import win32
            win32.set_dark_titlebar(self.root.winfo_id())

        self._start_control_server()
        self.macro.ensure()
        self._poll()

    def _setup_style(self):
        style = ttk.Style(self.root)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('TNotebook', background=PALETTE['bg'], borderwidth=0)
        style.configure('TNotebook.Tab', background=PALETTE['card'], foreground=PALETTE['muted'],
                        padding=(16, 8), font=(FONT_UI, 10, 'bold'), borderwidth=0)
        style.map('TNotebook.Tab',
                  background=[('selected', PALETTE['accent'])],
                  foreground=[('selected', '#ffffff')])
        style.configure('Dark.TCombobox', fieldbackground=PALETTE['input'], background=PALETTE['btn'],
                        foreground=PALETTE['text'], arrowcolor=PALETTE['text'], borderwidth=0)
        style.map('Dark.TCombobox',
                  fieldbackground=[('readonly', PALETTE['input'])],
                  foreground=[('readonly', PALETTE['text'])])
        style.configure('Vertical.TScrollbar', background=PALETTE['btn'], troughcolor=PALETTE['bg'],
                        bordercolor=PALETTE['bg'], arrowcolor=PALETTE['muted'])

    def _make_button(self, parent, text, command, bg=None, fg='#ffffff', font_size=10, bold=False, padx=14, pady=6):
        color = bg or PALETTE['btn']
        btn = tk.Button(
            parent, text=text, command=command, bg=color, fg=fg,
            activebackground=color, activeforeground=fg,
            disabledforeground=PALETTE['muted'],
            relief='flat', bd=0, cursor='hand2',
            font=(FONT_UI, font_size, 'bold' if bold else 'normal'),
            padx=padx, pady=pady,
        )
        return btn

    def _build_layout(self):
        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill='both', expand=True, padx=14, pady=(12, 8))

        dash_tab = tk.Frame(self.notebook, bg=PALETTE['bg'])
        settings_tab = tk.Frame(self.notebook, bg=PALETTE['bg'])
        self.notebook.add(dash_tab, text='Dashboard')
        self.notebook.add(settings_tab, text='Settings')

        self._build_dashboard(dash_tab)
        self._build_settings(settings_tab)

        self.toast_label = tk.Label(self.root, text='', bg=PALETTE['bg'], fg=PALETTE['accent'],
                                    font=(FONT_UI, 9), anchor='w', padx=18, pady=4)
        self.toast_label.pack(fill='x')

    def _build_dashboard(self, parent):
        body = tk.Frame(parent, bg=PALETTE['bg'], padx=6, pady=10)
        body.pack(fill='both', expand=True)

        # Hero status card
        hero = tk.Frame(body, bg=PALETTE['card'], highlightthickness=1,
                        highlightbackground=PALETTE['border'], padx=16, pady=14)
        hero.pack(fill='x', pady=(0, 12))

        top = tk.Frame(hero, bg=PALETTE['card'])
        top.pack(fill='x')
        self.status_dot = tk.Label(top, text='●', bg=PALETTE['card'], fg=PALETTE['muted'],
                                   font=(FONT_UI, 14))
        self.status_dot.pack(side='left', padx=(0, 10))
        texts = tk.Frame(top, bg=PALETTE['card'])
        texts.pack(side='left', fill='x', expand=True)
        self.status_title = tk.Label(texts, text='Stopped', bg=PALETTE['card'], fg=PALETTE['text'],
                                     font=(FONT_UI, 15, 'bold'), anchor='w')
        self.status_title.pack(fill='x')
        self.status_sub = tk.Label(texts, text='Press Start or F8 to fish.', bg=PALETTE['card'],
                                   fg=PALETTE['muted'], font=(FONT_UI, 9), anchor='w')
        self.status_sub.pack(fill='x')

        self.start_button = self._make_button(top, 'Start', self.toggle, bg=PALETTE['accent'],
                                              font_size=11, bold=True, padx=24, pady=8)
        self.start_button.pack(side='right', padx=(8, 0))
        self.pause_button = self._make_button(top, 'Pause', self.toggle_pause, padx=16, pady=8)
        self.pause_button.config(state='disabled')
        self.pause_button.pack(side='right')

        tools = tk.Frame(hero, bg=PALETTE['card'])
        tools.pack(fill='x', pady=(12, 0))
        for label, handler in (('Cast spot', self.pick_cast),
                               ('Test cast', self.test_cast),
                               ('Diagnose', self.diagnose)):
            self._make_button(tools, label, handler, font_size=9, padx=12, pady=5).pack(side='left', padx=(0, 8))
        self.cast_label = tk.Label(tools, text='', bg=PALETTE['card'], fg=PALETTE['muted'],
                                   font=(FONT_UI, 9), anchor='e')
        self.cast_label.pack(side='right', fill='x', expand=True)

        # 2x3 stats grid
        grid = tk.Frame(body, bg=PALETTE['bg'])
        grid.pack(fill='x', pady=(0, 12))
        for col in range(3):
            grid.columnconfigure(col, weight=1, uniform='stat')
        self.cards = {
            'fish': StatCard(grid, 'Fish caught', 'green'),
            'items': StatCard(grid, 'Items', 'amber'),
            'lost': StatCard(grid, 'Got away', 'red'),
            'blue': StatCard(grid, 'Blue coins earned', 'blue'),
            'rate': StatCard(grid, 'Catches / hour'),
            'time': StatCard(grid, 'Session'),
        }
        for i, card in enumerate(self.cards.values()):
            pad_x = (0, 6) if i % 3 == 0 else ((6, 0) if i % 3 == 2 else (3, 3))
            pad_y = (0, 6) if i < 3 else (6, 0)
            card.grid(row=i // 3, column=i % 3, sticky='nsew', padx=pad_x, pady=pad_y)

        # Wallet card
        wallet = tk.Frame(body, bg=PALETTE['card'], highlightthickness=1,
                          highlightbackground=PALETTE['border'], padx=16, pady=12)
        wallet.pack(fill='x', pady=(0, 10))
        tk.Label(wallet, text='WALLET', bg=PALETTE['card'], fg=PALETTE['muted'],
                 font=(FONT_UI, 8, 'bold'), anchor='w').pack(fill='x')
        balances = tk.Frame(wallet, bg=PALETTE['card'])
        balances.pack(fill='x', pady=(6, 4))
        balances.columnconfigure(0, weight=1)
        balances.columnconfigure(1, weight=1)
        self.balances = {}
        for idx, (coin, name) in enumerate((('blue', 'Blue coins'), ('gold', 'Gold coins'))):
            col_frame = tk.Frame(balances, bg=PALETTE['card'])
            col_frame.grid(row=0, column=idx, sticky='w')
            tk.Label(col_frame, text=name, bg=PALETTE['card'], fg=PALETTE['muted'],
                     font=(FONT_UI, 9), anchor='w').pack(anchor='w')
            val = tk.Label(col_frame, text='—', bg=PALETTE['card'], fg=PALETTE[coin],
                           font=(FONT_UI, 18, 'bold'), anchor='w')
            val.pack(anchor='w')
            self.balances[coin] = val
        self.wallet_note = tk.Label(wallet, text='Start fishing to read your coins.', bg=PALETTE['card'],
                                    fg=PALETTE['muted'], font=(FONT_UI, 8), anchor='w')
        self.wallet_note.pack(fill='x')

        # All-time summary
        self.lifetime_label = tk.Label(body, text='', bg=PALETTE['bg'], fg=PALETTE['muted'],
                                       font=(FONT_UI, 9), anchor='w')
        self.lifetime_label.pack(fill='x', pady=(0, 10))

        # Activity log card
        log_card = tk.Frame(body, bg=PALETTE['card'], highlightthickness=1,
                            highlightbackground=PALETTE['border'], padx=14, pady=12)
        log_card.pack(fill='both', expand=True)
        tk.Label(log_card, text='ACTIVITY', bg=PALETTE['card'], fg=PALETTE['muted'],
                 font=(FONT_UI, 8, 'bold'), anchor='w').pack(fill='x', pady=(0, 6))
        log_wrap = tk.Frame(log_card, bg=PALETTE['card'])
        log_wrap.pack(fill='both', expand=True)
        self.log_view = tk.Text(
            log_wrap, bg=PALETTE['card'], fg=PALETTE['text'],
            font=(FONT_MONO, 9), relief='flat', bd=0, wrap='word',
            state='disabled', height=10, highlightthickness=0,
        )
        scroll = ttk.Scrollbar(log_wrap, orient='vertical', command=self.log_view.yview)
        self.log_view.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.log_view.pack(side='left', fill='both', expand=True)
        for tag, key in (('time', 'time'), ('good', 'green'), ('bad', 'red'), ('warn', 'amber')):
            self.log_view.tag_configure(tag, foreground=PALETTE[key])

    def _build_settings(self, parent):
        canvas = tk.Canvas(parent, bg=PALETTE['bg'], highlightthickness=0)
        scroll = ttk.Scrollbar(parent, orient='vertical', command=canvas.yview)
        inner = tk.Frame(canvas, bg=PALETTE['bg'], padx=10, pady=10)
        inner_id = canvas.create_window((0, 0), window=inner, anchor='nw')
        canvas.configure(yscrollcommand=scroll.set)

        inner.bind('<Configure>', lambda _e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.bind('<Configure>', lambda e: canvas.itemconfigure(inner_id, width=e.width))
        canvas.bind('<Enter>', lambda _e: canvas.bind_all(
            '<MouseWheel>', lambda ev: canvas.yview_scroll(-1 * int(ev.delta / 120 or (1 if ev.delta > 0 else -1)), 'units')))
        canvas.bind('<Leave>', lambda _e: canvas.unbind_all('<MouseWheel>'))

        scroll.pack(side='right', fill='y')
        canvas.pack(side='left', fill='both', expand=True)

        self.rows = {}

        def make_group(title, subtitle=None):
            tk.Label(inner, text=title, bg=PALETTE['bg'], fg=PALETTE['text'],
                     font=(FONT_UI, 11, 'bold'), anchor='w').pack(fill='x', pady=(10, 2))
            if subtitle:
                tk.Label(inner, text=subtitle, bg=PALETTE['bg'], fg=PALETTE['muted'],
                         font=(FONT_UI, 8), anchor='w').pack(fill='x', pady=(0, 4))
            card = tk.Frame(inner, bg=PALETTE['card'], highlightthickness=1,
                            highlightbackground=PALETTE['border'], padx=14, pady=8)
            card.pack(fill='x', pady=(2, 6))
            return card

        # Catch choice
        catch_card = make_group('After a catch', 'Items ("Something on the line!") are always collected.')
        row = tk.Frame(catch_card, bg=PALETTE['card'])
        row.pack(fill='x', pady=4)
        tk.Label(row, text='On "Fish Caught!"', bg=PALETTE['card'], fg=PALETTE['text'],
                 font=(FONT_UI, 10)).pack(side='left')
        self.choice_var = tk.StringVar(value='Sell' if self.cfg['dialog_choice'] == 'sell' else 'Keep')
        choice_box = ttk.Combobox(row, textvariable=self.choice_var, values=('Keep', 'Sell'),
                                  state='readonly', width=14, style='Dark.TCombobox')
        choice_box.pack(side='right')
        choice_box.bind('<<ComboboxSelected>>', lambda _e: self._schedule_save())

        # Input mode
        if IS_WINDOWS:
            inp_card = make_group('Game input', 'Keep the Gridmere window visible and focused while fishing.')
            row = tk.Frame(inp_card, bg=PALETTE['card'])
            row.pack(fill='x', pady=4)
            tk.Label(row, text='Input backend', bg=PALETTE['card'], fg=PALETTE['text'],
                     font=(FONT_UI, 10)).pack(side='left')
            self.input_var = tk.StringVar(value='Focused (Win32)')
            tk.Label(row, text='Focused (Win32)', bg=PALETTE['card'], fg=PALETTE['muted'],
                     font=(FONT_UI, 10)).pack(side='right')
        else:
            inp_card = make_group('Game input', 'Background needs the game started with run_game.sh.')
            row = tk.Frame(inp_card, bg=PALETTE['card'])
            row.pack(fill='x', pady=4)
            tk.Label(row, text='Input', bg=PALETTE['card'], fg=PALETTE['text'],
                     font=(FONT_UI, 10)).pack(side='left')
            self.input_var = tk.StringVar(value='Background' if self.cfg.get('input') == 'x11' else 'Focused')
            inp_box = ttk.Combobox(row, textvariable=self.input_var, values=('Background', 'Focused'),
                                   state='readonly', width=14, style='Dark.TCombobox')
            inp_box.pack(side='right')
            inp_box.bind('<<ComboboxSelected>>', lambda _e: self._schedule_save())

        groups = [
            ('Controls', None, ['left_key', 'right_key', 'catch_key']),
            ('Quick checks', None, ['solve_checks', 'solve_delay', 'type_gap']),
            ('Fishing', None, ['deadband', 'lead', 'catch_at', 'cast_settle', 'bite_timeout',
                               'result_timeout', 'resume_after', 'cast_jitter']),
            ('Human-like timing', 'Seconds as min-max; a random value in between is used each time.',
             ['hook_delay', 'reel_delay', 'dialog_delay', 'recast_delay', 'steer_lag', 'key_hold']),
            ('Safety & alerts',
             'Limits are off at 0. Supports Discord, ntfy, and generic HTTP webhooks.',
             ['alert_sound', 'webhook_url', 'max_no_bite_timeouts', 'max_session_minutes',
              'max_session_catches', 'max_session_coins', 'break_every_minutes',
              'break_duration_minutes']),
        ]
        spec = {key: (label, kind, lo, hi, step) for key, label, kind, lo, hi, step in SETTINGS}
        for title, desc, keys in groups:
            card = make_group(title, desc)
            for key in keys:
                label, kind, lo, hi, step = spec[key]
                value = self.cfg[key]
                row = tk.Frame(card, bg=PALETTE['card'])
                row.pack(fill='x', pady=4)
                caption = label + (' (s, min-max)' if kind == 'range' else '')
                tk.Label(row, text=caption, bg=PALETTE['card'], fg=PALETTE['text'],
                         font=(FONT_UI, 10)).pack(side='left')
                if kind == 'bool':
                    var = tk.BooleanVar(value=bool(value))
                    widget = tk.Checkbutton(
                        row, variable=var, bg=PALETTE['card'], activebackground=PALETTE['card'],
                        selectcolor=PALETTE['input'], fg=PALETTE['text'],
                        highlightthickness=0, bd=0, command=self._schedule_save,
                    )
                    widget.pack(side='right')
                    self.rows[key] = (widget, var, kind, lo, hi)
                else:
                    var = tk.StringVar(
                        value=format_range(value) if kind == 'range' else
                              f'{value:g}' if kind == 'float' else str(value)
                    )
                    width = 30 if kind == 'optional_text' else 16
                    justify = 'left' if kind == 'optional_text' else 'right'
                    entry = tk.Entry(
                        row, textvariable=var, width=width, justify=justify,
                        bg=PALETTE['input'], fg=PALETTE['text'], insertbackground=PALETTE['text'],
                        relief='flat', highlightthickness=1, highlightbackground=PALETTE['border'],
                        highlightcolor=PALETTE['accent'], font=(FONT_MONO, 10),
                    )
                    entry.pack(side='right', ipady=3)
                    var.trace_add('write', lambda *_a: self._schedule_save())
                    self.rows[key] = (entry, var, kind, lo, hi)

    def _collect(self):
        input_mode = 'windows' if IS_WINDOWS else ('x11' if self.input_var.get() == 'Background' else 'wayland')
        new = dict(self.cfg,
                   dialog_choice='sell' if self.choice_var.get() == 'Sell' else 'keep',
                   input=input_mode)
        ok = True
        for key, (widget, var, kind, lo, hi) in self.rows.items():
            if kind == 'bool':
                new[key] = bool(var.get())
                continue
            widget.config(bg=PALETTE['input'], highlightbackground=PALETTE['border'])
            try:
                raw = var.get().strip()
                if kind == 'float':
                    val = float(raw)
                    if not lo <= val <= hi:
                        raise ValueError('range')
                    new[key] = round(val, 4)
                elif kind == 'range':
                    new[key] = parse_range(raw, lo, hi)
                elif kind == 'optional_text':
                    new[key] = raw
                else:
                    text = raw.lower()
                    if not text:
                        raise ValueError('empty')
                    new[key] = text
            except ValueError:
                widget.config(bg=PALETTE['input_err'], highlightbackground=PALETTE['red'])
                ok = False
        return new if ok else None

    def _schedule_save(self):
        if self.save_after is not None:
            self.root.after_cancel(self.save_after)
        self.save_after = self.root.after(600, self._save)

    def _save(self):
        self.save_after = None
        new = self._collect()
        if new is not None and new != self.cfg:
            self.cfg = new
            save_cfg(self.cfg)
            note = ' — applies on next Start' if self.running else ''
            self.toast(f'Settings saved{note}')

    def toast(self, text):
        self.toast_label.config(text=text)
        if self.toast_after is not None:
            self.root.after_cancel(self.toast_after)
        self.toast_after = self.root.after(2500, lambda: self.toast_label.config(text=''))

    # -- runner messages & polling -------------------------------------------
    def _poll(self):
        if IS_WINDOWS:
            from gridmere_fisher.platform import win32
            pressed = win32.f8_down()
            if pressed and not self._f8_was_down:
                self._debounced_toggle()
            self._f8_was_down = pressed

        while True:
            try:
                msg = self.inbox.get_nowait()
            except queue.Empty:
                break
            self.on_message(msg)
        self.root.after(30, self._poll)

    def on_message(self, msg):
        kind = msg.get('type')
        if kind == 'log':
            self.append_log(msg['line'])
        elif kind == 'running':
            self.set_running(msg['value'])
        elif kind == 'stats':
            self.show_stats(msg['data'])
        elif kind == 'capture':
            self.on_capture(msg)
        elif kind == 'toggle':
            self._debounced_toggle()
        elif kind == 'exited':
            self.set_running(False)

    def append_log(self, line):
        stamp, _, text = line.partition(' ')
        lowered = text.lower()
        tag = ('good' if any(w in lowered for w in ('caught', 'clicked', 'item on')) else
               'bad' if any(w in lowered for w in ('stopped:', 'failed', 'got away', 'quick check')) else
               'warn' if any(w in lowered for w in ('warning', 'missed')) else None)
        self.log_view.config(state='normal')
        self.log_view.insert('end', stamp + '  ', 'time')
        if tag:
            self.log_view.insert('end', text + '\n', tag)
        else:
            self.log_view.insert('end', text + '\n')
        lines = int(self.log_view.index('end-1c').split('.')[0])
        if lines > 500:
            self.log_view.delete('1.0', f'{lines - 500}.0')
        self.log_view.see('end')
        self.log_view.config(state='disabled')

    def set_status(self, title, colour, sub=None):
        self.status_title.config(text=title)
        if sub is not None:
            self.status_sub.config(text=sub)
        self.status_dot.config(fg=PALETTE.get(colour, PALETTE['muted']))

    def set_running(self, running):
        if running == self.running:
            return
        self.running = running
        self.session_paused = False
        self.pause_pending = None
        self.pause_button.config(text='Pause', state='normal' if running else 'disabled')
        if running:
            self.cards['fish'].set('0', '0 sold · 0 kept')
            self.cards['items'].set('0', 'Chests and other pulls')
            self.cards['lost'].set('0', 'Waiting for the first result')
            self.cards['blue'].set('—', 'Reading starting balance…')
            self.cards['rate'].set('—', 'After one active minute')
            self.cards['time'].set('0:00', 'Active fishing time')
            for balance in self.balances.values():
                balance.config(text='—')
            self.wallet_note.config(text='Reading wallet balances…')
            self.start_button.config(text='Stop', bg=PALETTE['red_bg'], activebackground=PALETTE['red_bg'])
            self.set_status('Starting…', 'accent', 'Focusing the game')
        else:
            self.start_button.config(text='Start', bg=PALETTE['accent'], activebackground=PALETTE['accent'])
            self.set_status('Stopped', 'muted', 'Press Start or F8 to fish.')
            self.lifetime.commit()
            self._show_lifetime()

    def show_stats(self, s):
        mode = s['mode']
        title, colour = MODES.get(mode, (mode, 'accent'))
        self.session_paused = mode == 'session_paused'
        if self.pause_pending == self.session_paused:
            self.pause_pending = None
        self.pause_button.config(
            text='Resume' if self.session_paused else 'Pause',
            state='normal' if (self.running and self.pause_pending is None) else 'disabled',
        )
        elapsed = fmt_duration(s['elapsed'])
        status = (f'{elapsed} active fishing time' if self.session_paused else
                  f"{s.get('fps', 0):.0f} fps  ·  {elapsed} active")
        self.set_status(title, colour, status)
        c = self.cards
        c['fish'].set(fmt_int(s['fish']), f"{s['sold']:,} sold · {s['kept']:,} kept")
        c['items'].set(fmt_int(s['items']), 'Chests and other pulls')
        c['lost'].set(fmt_int(s['lost']), f"{s['success']:.0%} of attempts landed"
                      if s['success'] is not None else 'Waiting for the first result')
        c['rate'].set(f"{s['per_hour']:.0f}" if s['per_hour'] is not None else '—',
                      'Fish and items' if s['per_hour'] is not None else 'After one active minute')
        solved = s.get('checks_solved', 0)
        retried = s.get('checks_retried', 0)
        failed = s.get('checks_failed', 0)
        time_sub = (f'Checks: {solved} solved · {retried} retried · {failed} manual'
                    if (solved or retried or failed) else 'Active fishing time')
        c['time'].set(elapsed, time_sub)
        if s['ocr']:
            per_hour = s['blue_per_hour']
            earned = s['blue_earned']
            c['blue'].set(fmt_int(earned, sign=bool(earned)),
                          f'{per_hour:,.0f} / active hour' if per_hour is not None else
                          'Net change this session' if earned is not None else 'Reading starting balance…')
            for coin, balance in self.balances.items():
                balance.config(text=fmt_int(s[coin]))
            self.wallet_note.config(text='Last confirmed balances' if s['blue'] is not None
                                    or s['gold'] is not None else 'Reading wallet balances…')
        else:
            c['blue'].set('—', 'Requires Tesseract')
            self.wallet_note.config(text='Install Tesseract OCR to read wallet balances.')
        self.lifetime.update(s)
        self._show_lifetime()

    def _show_lifetime(self):
        t = self.lifetime.totals
        self.lifetime_label.config(
            text=f"All time   {t['fish']:,} fish  ·  {t['items']:,} items  ·  "
                 f"{t['lost']:,} got away  ·  {t['blue_earned']:+,} blue coins  ·  "
                 f"{fmt_duration(t['seconds'])} fishing",
        )

    def _show_cast(self):
        point = self.cfg.get('cast_point')
        self.cast_label.config(
            text=f"Cast spot {point[0]}, {point[1]} on {self.cfg.get('game_output') or '?'}"
            if point else 'No cast spot yet',
        )

    # -- actions -------------------------------------------------------------
    def _debounced_toggle(self):
        now = time.monotonic()
        if now - self._last_toggle < 0.25:
            return
        self._last_toggle = now
        self.toggle()

    def toggle(self):
        if self.running:
            self.macro.send(cmd='stop')
            self.set_status('Stopping…', 'amber')
            return
        self._save()
        if not self.cfg.get('cast_point'):
            self.toast('Pick a cast spot first')
            return
        self.macro.send(cmd='start', cfg=self.cfg)

    def toggle_pause(self):
        if self.running and self.pause_pending is None:
            self.pause_pending = not self.session_paused
            self.pause_button.config(state='disabled')
            self.macro.send(cmd='pause' if self.pause_pending else 'resume')

    def pick_cast(self):
        if self.running:
            self.toast('Stop fishing first')
            return
        self.macro.send(cmd='capture', purpose='cast', cfg=self.cfg)

    def test_cast(self):
        if not self.cfg.get('cast_point'):
            self.toast('Pick a cast spot first')
            return
        self.macro.send(cmd='test_cast', cfg=self.cfg)

    def diagnose(self):
        self.macro.send(cmd='capture', purpose='diagnose', cfg=self.cfg)

    def on_capture(self, msg):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()
        if msg['purpose'] == 'diagnose':
            self.append_log(time.strftime('%H:%M:%S ') + msg['text'])
            self.toast('Saved diagnose.png')
            return

        def picked(point):
            self.cfg.update(cast_point=point, game_output=msg['output'])
            save_cfg(self.cfg)
            self._show_cast()
            self.toast(f'Cast spot set to {point[0]}, {point[1]}')
        CastPicker(self.root, msg['path'], self.cfg.get('cast_point'), picked)

    # -- --toggle control IPC ------------------------------------------------
    def _start_control_server(self):
        if IS_WINDOWS:
            CONTROL_PORT_FILE.parent.mkdir(parents=True, exist_ok=True)
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.bind(('127.0.0.1', 0))
            server.listen(2)
            self.server = server
            CONTROL_PORT_FILE.write_text(str(server.getsockname()[1]), encoding='utf-8')
        else:
            try:
                CONTROL_SOCKET.unlink()
            except FileNotFoundError:
                pass
            CONTROL_SOCKET.parent.mkdir(parents=True, exist_ok=True)
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(CONTROL_SOCKET))
            os.chmod(CONTROL_SOCKET, 0o600)
            server.listen(2)
            self.server = server

        def serve():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                with conn:
                    try:
                        if conn.recv(16).strip() == b'toggle':
                            self.inbox.put({'type': 'toggle'})
                    except OSError:
                        pass
        threading.Thread(target=serve, daemon=True).start()

    def _on_close(self):
        self._save()
        self.macro.close()
        self.lifetime.commit()
        try:
            if self.server is not None:
                self.server.close()
            if IS_WINDOWS:
                CONTROL_PORT_FILE.unlink(missing_ok=True)
            else:
                CONTROL_SOCKET.unlink(missing_ok=True)
        except OSError:
            pass
        self.root.destroy()


def main():
    if IS_WINDOWS:
        from gridmere_fisher.platform import win32
        win32.enable_dpi_awareness()
    root = tk.Tk()
    FisherWindow(root)
    root.mainloop()
    return 0


if __name__ == '__main__':
    sys.exit(main())
