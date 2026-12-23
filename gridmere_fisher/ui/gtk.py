#!/usr/bin/python3
"""Gridmere Fisher window (GTK4 + libadwaita, system Python).

The macro itself runs in gridmere_fisher/runner.py under the Python that has OpenCV
(GMF_BOT_PYTHON); this window starts it and talks to it over JSON lines.
"""
import json
import os
import socket
import subprocess
import sys
import threading
import time

import gi

gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
gi.require_version('GdkPixbuf', '2.0')
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk  # noqa: E402

from gridmere_fisher.config import (CONTROL_SOCKET, SETTINGS, Lifetime, format_range,  # noqa: E402
                       load_cfg, parse_range, resource_dir, runner_command, save_cfg)

APP_ID = 'io.github.gridmere.Fisher'

MODES = {
    'cast': ('Casting', 'accent'), 'wait': ('Waiting for a bite', 'accent'), 'bite': ('Bite!', 'amber'),
    'minigame': ('Reeling in', 'green'), 'result': ('Checking the catch', 'accent'),
    'dialog': ('Collecting the catch', 'green'), 'paused': ('Quick check — answer it', 'red'),
    'session_paused': ('Session paused', 'amber'), 'starting': ('Starting…', 'accent'),
}

CSS = b"""
.pad { padding: 16px 18px; }
.hero-title { font-size: 17pt; font-weight: 800; }
.stat-caption { font-size: 8.5pt; font-weight: 700; letter-spacing: 1px; }
.stat-value { font-size: 25pt; font-weight: 800; font-feature-settings: "tnum"; }
.dot { font-size: 13pt; }
.c-accent { color: @accent_color; }
.c-green { color: @success_color; }
.c-red { color: @error_color; }
.c-amber { color: @warning_color; }
.c-blue { color: #3db8ff; }
.c-gold { color: #f6c945; }
.c-muted { color: alpha(currentColor, 0.45); }
.wallet-balance { font-size: 21pt; font-weight: 800; font-feature-settings: "tnum"; }
textview.log, textview.log text { background: transparent; font-family: monospace; font-size: 9.5pt; }
.start-button { padding: 10px 30px; font-size: 12pt; font-weight: 800; }
"""


def fmt_int(value, sign=False):
    if value is None:
        return '—'
    return f'{value:+,}' if sign else f'{value:,}'


def fmt_duration(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f'{h}:{m:02d}:{s:02d}' if h else f'{m}:{s:02d}'


# ---------------------------------------------------------------------------
class MacroProcess:
    """The gridmere_fisher/runner.py child process."""

    def __init__(self, on_message):
        self.on_message = on_message
        self.proc = None

    def ensure(self):
        if self.proc is not None and self.proc.poll() is None:
            return
        self.proc = subprocess.Popen(runner_command(), cwd=resource_dir(),
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     text=True, encoding='utf-8', errors='replace', bufsize=1)
        threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()

    def _read(self, proc):
        for line in proc.stdout:
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            GLib.idle_add(self.on_message, msg)
        GLib.idle_add(self.on_message, {'type': 'exited', 'code': proc.wait()})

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
                self.proc.stdin.close()  # the runner stops fishing and exits
                self.proc.wait(timeout=4)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()


# ---------------------------------------------------------------------------
class StatCard(Gtk.Box):
    def __init__(self, caption, colour=None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.add_css_class('card')
        self.add_css_class('pad')
        label = Gtk.Label(label=caption.upper(), xalign=0)
        label.add_css_class('stat-caption')
        label.add_css_class('dim-label')
        self.value = Gtk.Label(label='—', xalign=0)
        self.value.add_css_class('stat-value')
        if colour:
            self.value.add_css_class(f'c-{colour}')
        self.sub = Gtk.Label(label=' ', xalign=0)
        self.sub.add_css_class('caption')
        self.sub.add_css_class('dim-label')
        for widget in (label, self.value, self.sub):
            self.append(widget)

    def set(self, value, sub=' '):
        self.value.set_label(value)
        self.sub.set_label(sub or ' ')


class CastPicker(Adw.Window):
    """Show a capture of the game; the click becomes the new cast spot."""

    def __init__(self, parent, path, current, on_pick):
        super().__init__(transient_for=parent, modal=True, title='Pick the cast spot')
        self.on_pick = on_pick
        self.pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
        w, h = self.pixbuf.get_width(), self.pixbuf.get_height()
        self.scale = min(1.0, 1280 / w, 720 / h)
        self.current = current

        area = Gtk.DrawingArea(content_width=int(w * self.scale), content_height=int(h * self.scale))
        area.set_draw_func(self._draw)
        click = Gtk.GestureClick()
        click.connect('released', self._clicked)
        area.add_controller(click)
        area.set_cursor(Gdk.Cursor.new_from_name('crosshair'))

        hint = Gtk.Label(label='Click the water where you cast.  Esc cancels.')
        hint.add_css_class('dim-label')
        hint.set_margin_top(8)
        hint.set_margin_bottom(10)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        header = Adw.HeaderBar()
        box.append(header)
        box.append(area)
        box.append(hint)
        self.set_content(box)

        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', lambda c, k, *a: k == Gdk.KEY_Escape and (self.close() or True))
        self.add_controller(keys)

    def _draw(self, area, cr, width, height):
        cr.scale(self.scale, self.scale)
        Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, 0, 0)
        cr.paint()
        if self.current:
            cr.set_source_rgb(1.0, 0.85, 0.2)
            cr.set_line_width(4 / self.scale)
            cr.arc(self.current[0], self.current[1], 12, 0, 6.2832)
            cr.stroke()

    def _clicked(self, gesture, n, x, y):
        self.on_pick([round(x / self.scale), round(y / self.scale)])
        self.close()


# ---------------------------------------------------------------------------
class FisherWindow(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title='Gridmere Fisher', default_width=820, default_height=900)
        self.cfg = load_cfg()
        self.lifetime = Lifetime()
        self.running = False
        self.session_paused = False
        self.pause_pending = None
        self.save_source = None
        self.macro = MacroProcess(self.on_message)

        self.toasts = Adw.ToastOverlay()
        stack = Adw.ViewStack()
        stack.add_titled_with_icon(self._dashboard(), 'dashboard', 'Dashboard', 'view-grid-symbolic')
        stack.add_titled_with_icon(self._settings(), 'settings', 'Settings', 'emblem-system-symbolic')
        self.toasts.set_child(stack)

        header = Adw.HeaderBar()
        header.set_title_widget(Adw.ViewSwitcher(stack=stack, policy=Adw.ViewSwitcherPolicy.WIDE))
        view = Adw.ToolbarView()
        view.add_top_bar(header)
        view.set_content(self.toasts)
        self.set_content(view)

        toggle = Gio.SimpleAction.new('toggle', None)
        toggle.connect('activate', lambda *a: self.toggle())
        self.add_action(toggle)
        app.set_accels_for_action('win.toggle', ['F8'])
        self.connect('close-request', self._on_close)

        self._show_cast()
        self._show_lifetime()
        self._start_control_socket()
        self.macro.ensure()

    # -- dashboard -----------------------------------------------------------
    def _dashboard(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        for side in ('top', 'bottom', 'start', 'end'):
            getattr(page, f'set_margin_{side}')(20)

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        hero.add_css_class('card')
        hero.add_css_class('pad')
        top = Gtk.Box(spacing=12)
        self.status_dot = Gtk.Label(label='●')
        self.status_dot.add_css_class('dot')
        self.status_dot.add_css_class('c-muted')
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, hexpand=True, valign=Gtk.Align.CENTER)
        self.status_title = Gtk.Label(label='Stopped', xalign=0)
        self.status_title.add_css_class('hero-title')
        self.status_sub = Gtk.Label(label='Press Start or F8 to fish.', xalign=0)
        self.status_sub.add_css_class('dim-label')
        texts.append(self.status_title)
        texts.append(self.status_sub)
        self.start_button = Gtk.Button(label='Start', valign=Gtk.Align.CENTER)
        self.start_button.add_css_class('pill')
        self.start_button.add_css_class('suggested-action')
        self.start_button.add_css_class('start-button')
        self.start_button.connect('clicked', lambda b: self.toggle())
        self.pause_button = Gtk.Button(label='Pause', valign=Gtk.Align.CENTER, sensitive=False)
        self.pause_button.add_css_class('pill')
        self.pause_button.connect('clicked', lambda b: self.toggle_pause())
        top.append(self.status_dot)
        top.append(texts)
        top.append(self.pause_button)
        top.append(self.start_button)
        hero.append(top)

        tools = Gtk.Box(spacing=8)
        for label, icon, handler in (('Cast spot', 'find-location-symbolic', self.pick_cast),
                                     ('Test cast', 'input-mouse-symbolic', self.test_cast),
                                     ('Diagnose', 'camera-photo-symbolic', self.diagnose)):
            button = Gtk.Button(child=Adw.ButtonContent(label=label, icon_name=icon))
            button.connect('clicked', lambda b, h=handler: h())
            tools.append(button)
        self.cast_label = Gtk.Label(xalign=1, hexpand=True)
        self.cast_label.add_css_class('dim-label')
        self.cast_label.add_css_class('caption')
        tools.append(self.cast_label)
        hero.append(tools)
        page.append(hero)

        grid = Gtk.Grid(column_spacing=12, row_spacing=12, column_homogeneous=True)
        self.cards = {
            'fish': StatCard('Fish caught', 'green'), 'items': StatCard('Items', 'amber'),
            'lost': StatCard('Got away', 'red'), 'blue': StatCard('Blue coins earned', 'blue'),
            'rate': StatCard('Catches / hour'), 'time': StatCard('Session'),
        }
        for i, card in enumerate(self.cards.values()):
            grid.attach(card, i % 3, i // 3, 1, 1)
        page.append(grid)

        wallet = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        wallet.add_css_class('card')
        wallet.add_css_class('pad')
        caption = Gtk.Label(label='WALLET', xalign=0)
        caption.add_css_class('stat-caption')
        caption.add_css_class('dim-label')
        wallet.append(caption)
        balances = Gtk.Box(spacing=24, homogeneous=True)
        self.balances = {}
        for coin, name in (('blue', 'Blue coins'), ('gold', 'Gold coins')):
            balance = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            label = Gtk.Label(label=name, xalign=0)
            label.add_css_class('dim-label')
            value = Gtk.Label(label='—', xalign=0)
            value.add_css_class('wallet-balance')
            value.add_css_class(f'c-{coin}')
            self.balances[coin] = value
            balance.append(label)
            balance.append(value)
            balances.append(balance)
        wallet.append(balances)
        self.wallet_note = Gtk.Label(label='Start fishing to read your coins.', xalign=0, wrap=True)
        self.wallet_note.add_css_class('caption')
        self.wallet_note.add_css_class('dim-label')
        wallet.append(self.wallet_note)
        page.append(wallet)

        self.lifetime_label = Gtk.Label(xalign=0)
        self.lifetime_label.add_css_class('dim-label')
        page.append(self.lifetime_label)

        log_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, vexpand=True)
        log_card.add_css_class('card')
        log_card.add_css_class('pad')
        heading = Gtk.Label(label='ACTIVITY', xalign=0)
        heading.add_css_class('stat-caption')
        heading.add_css_class('dim-label')
        self.log_view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.log_view.add_css_class('log')
        buffer = self.log_view.get_buffer()
        for tag, colour in (('time', '#6b7690'), ('good', '#35d07f'), ('bad', '#ff6b78'), ('warn', '#ffb547')):
            buffer.create_tag(tag, foreground=colour)
        self.log_scroll = Gtk.ScrolledWindow(child=self.log_view, vexpand=True, min_content_height=200)
        log_card.append(heading)
        log_card.append(self.log_scroll)
        page.append(log_card)

        clamp = Adw.Clamp(maximum_size=980, child=page)
        return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

    # -- settings ------------------------------------------------------------
    def _settings(self):
        page = Adw.PreferencesPage()
        self.rows = {}

        catch = Adw.PreferencesGroup(title='After a catch')
        self.choice_row = Adw.ComboRow(title='On “Fish Caught!”',
                                       subtitle='Items (“Something on the line!”) are always collected',
                                       model=Gtk.StringList.new(['Keep', 'Sell']))
        self.choice_row.set_selected(1 if self.cfg['dialog_choice'] == 'sell' else 0)
        self.choice_row.connect('notify::selected', lambda *a: self._schedule_save())
        catch.add(self.choice_row)
        page.add(catch)

        game = Adw.PreferencesGroup(title='Game input',
                                    description='Background needs the game started with run_game.sh.')
        self.input_row = Adw.ComboRow(title='Input', subtitle='Background lets you use other windows',
                                      model=Gtk.StringList.new(['Background', 'Focused']))
        self.input_row.set_selected(0 if self.cfg.get('input') == 'x11' else 1)
        self.input_row.connect('notify::selected', lambda *a: self._schedule_save())
        game.add(self.input_row)
        page.add(game)

        groups = [('Controls', None, ['left_key', 'right_key', 'catch_key']),
                  ('Quick checks', None, ['solve_checks', 'solve_delay', 'type_gap']),
                  ('Fishing', None, ['deadband', 'lead', 'catch_at', 'cast_settle', 'bite_timeout',
                                     'result_timeout', 'resume_after', 'cast_jitter']),
                  ('Human-like timing', 'Seconds as min-max; a random value in between is used each time.',
                   ['hook_delay', 'reel_delay', 'dialog_delay', 'recast_delay', 'steer_lag', 'key_hold']),
                  ('Safety & alerts',
                   'Limits are off at 0. Supports Discord, ntfy, and generic HTTP webhooks.',
                   ['alert_sound', 'webhook_url', 'max_no_bite_timeouts', 'max_session_minutes',
                    'max_session_catches', 'max_session_coins', 'break_every_minutes',
                    'break_duration_minutes'])]
        spec = {key: (label, kind, lo, hi, step) for key, label, kind, lo, hi, step in SETTINGS}
        for title, description, keys in groups:
            group = Adw.PreferencesGroup(title=title, description=description)
            for key in keys:
                label, kind, lo, hi, step = spec[key]
                value = self.cfg[key]
                if kind == 'bool':
                    row = Adw.SwitchRow(title=label, active=bool(value))
                    row.connect('notify::active', lambda *a: self._schedule_save())
                elif kind == 'float':
                    digits = 0 if step >= 1 else (1 if step >= 0.1 else 2)
                    row = Adw.SpinRow(title=label, digits=digits,
                                      adjustment=Gtk.Adjustment(lower=lo, upper=hi, step_increment=step,
                                                                page_increment=step * 10, value=value))
                    row.connect('notify::value', lambda *a: self._schedule_save())
                else:
                    row = Adw.EntryRow(title=label + (' (s, min-max)' if kind == 'range' else ''))
                    row.set_text(format_range(value) if kind == 'range' else str(value))
                    row.connect('changed', lambda *a: self._schedule_save())
                self.rows[key] = (row, kind, lo, hi)
                group.add(row)
            page.add(group)
        return page

    def _collect(self):
        """Settings from the form, or None if a field is invalid (it gets marked)."""
        new = dict(self.cfg, dialog_choice='sell' if self.choice_row.get_selected() == 1 else 'keep',
                   input='x11' if self.input_row.get_selected() == 0 else 'wayland')
        ok = True
        for key, (row, kind, lo, hi) in self.rows.items():
            row.remove_css_class('error')
            try:
                if kind == 'bool':
                    new[key] = bool(row.get_active())
                elif kind == 'float':
                    new[key] = round(row.get_value(), 4)
                elif kind == 'range':
                    new[key] = parse_range(row.get_text(), lo, hi)
                elif kind == 'optional_text':
                    new[key] = row.get_text().strip()
                else:
                    text = row.get_text().strip().lower()
                    if not text:
                        raise ValueError('empty')
                    new[key] = text
            except ValueError:
                row.add_css_class('error')
                ok = False
        return new if ok else None

    def _schedule_save(self):
        if self.save_source:
            GLib.source_remove(self.save_source)
        self.save_source = GLib.timeout_add(600, self._save)

    def _save(self):
        self.save_source = None
        new = self._collect()
        if new is not None and new != self.cfg:
            self.cfg = new
            save_cfg(self.cfg)
            note = ' — applies on next Start' if self.running else ''
            self.toast(f'Settings saved{note}')
        return False

    # -- runner messages -----------------------------------------------------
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
        elif kind == 'exited':
            self.set_running(False)
        return False

    def append_log(self, line):
        stamp, _, text = line.partition(' ')
        lowered = text.lower()
        tag = ('good' if any(w in lowered for w in ('caught', 'clicked', 'item on')) else
               'bad' if any(w in lowered for w in ('stopped:', 'failed', 'got away', 'quick check')) else
               'warn' if any(w in lowered for w in ('warning', 'missed')) else None)
        buffer = self.log_view.get_buffer()
        end = buffer.get_end_iter()
        buffer.insert_with_tags_by_name(end, stamp + '  ', 'time')
        if tag:
            buffer.insert_with_tags_by_name(buffer.get_end_iter(), text + '\n', tag)
        else:
            buffer.insert(buffer.get_end_iter(), text + '\n')
        if buffer.get_line_count() > 500:
            start = buffer.get_start_iter()
            buffer.delete(start, buffer.get_iter_at_line(buffer.get_line_count() - 500)[1])
        GLib.idle_add(self._scroll_log)

    def _scroll_log(self):
        adj = self.log_scroll.get_vadjustment()
        adj.set_value(adj.get_upper())
        return False

    def set_status(self, title, colour, sub=None):
        self.status_title.set_label(title)
        if sub is not None:
            self.status_sub.set_label(sub)
        for c in ('accent', 'green', 'red', 'amber', 'muted'):
            self.status_dot.remove_css_class(f'c-{c}')
        self.status_dot.add_css_class(f'c-{colour}')

    def set_running(self, running):
        if running == self.running:
            return
        self.running = running
        self.session_paused = False
        self.pause_pending = None
        self.pause_button.set_label('Pause')
        self.pause_button.set_sensitive(running)
        if running:
            self.cards['fish'].set('0', '0 sold · 0 kept')
            self.cards['items'].set('0', 'Chests and other pulls')
            self.cards['lost'].set('0', 'Waiting for the first result')
            self.cards['blue'].set('—', 'Reading starting balance…')
            self.cards['rate'].set('—', 'After one active minute')
            self.cards['time'].set('0:00', 'Active fishing time')
            for balance in self.balances.values():
                balance.set_label('—')
            self.wallet_note.set_label('Reading wallet balances…')
            self.start_button.set_label('Stop')
            self.start_button.remove_css_class('suggested-action')
            self.start_button.add_css_class('destructive-action')
            self.set_status('Starting…', 'accent', 'Focusing the game')
        else:
            self.start_button.set_label('Start')
            self.start_button.remove_css_class('destructive-action')
            self.start_button.add_css_class('suggested-action')
            self.set_status('Stopped', 'muted', 'Press Start or F8 to fish.')
            self.lifetime.commit()
            self._show_lifetime()

    def show_stats(self, s):
        mode = s['mode']
        title, colour = MODES.get(mode, (mode, 'accent'))
        self.session_paused = mode == 'session_paused'
        if self.pause_pending == self.session_paused:
            self.pause_pending = None
        self.pause_button.set_label('Resume' if self.session_paused else 'Pause')
        self.pause_button.set_sensitive(self.running and self.pause_pending is None)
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
                balance.set_label(fmt_int(s[coin]))
            self.wallet_note.set_label('Last confirmed balances' if s['blue'] is not None
                                       or s['gold'] is not None else 'Reading wallet balances…')
        else:
            c['blue'].set('—', 'Requires Tesseract')
            self.wallet_note.set_label('Install Tesseract to read wallet balances.')
        self.lifetime.update(s)
        self._show_lifetime()

    def _show_lifetime(self):
        t = self.lifetime.totals
        self.lifetime_label.set_label(f"All time   {t['fish']:,} fish  ·  {t['items']:,} items  ·  "
                                      f"{t['lost']:,} got away  ·  {t['blue_earned']:+,} blue coins  ·  "
                                      f"{fmt_duration(t['seconds'])} fishing")

    def _show_cast(self):
        point = self.cfg.get('cast_point')
        self.cast_label.set_label(f"Cast spot {point[0]}, {point[1]} on {self.cfg.get('game_output') or '?'}"
                                  if point else 'No cast spot yet')

    def toast(self, text):
        self.toasts.add_toast(Adw.Toast(title=text, timeout=2))

    # -- actions -------------------------------------------------------------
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
            self.pause_button.set_sensitive(False)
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
        self.present()  # capturing focused the game; come back
        if msg['purpose'] == 'diagnose':
            self.append_log(time.strftime('%H:%M:%S ') + msg['text'])
            self.toast('Saved diagnose.png')
            return

        def picked(point):
            self.cfg.update(cast_point=point, game_output=msg['output'])
            save_cfg(self.cfg)
            self._show_cast()
            self.toast(f'Cast spot set to {point[0]}, {point[1]}')
        CastPicker(self, msg['path'], self.cfg.get('cast_point'), picked).present()

    # -- F8 from anywhere (niri bind runs `gridmere_fisher.py --toggle`) ------
    def _start_control_socket(self):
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
                    if conn.recv(16).strip() == b'toggle':
                        GLib.idle_add(lambda: self.toggle() and False)
        threading.Thread(target=serve, daemon=True).start()

    def _on_close(self, *args):
        self._save()
        self.macro.close()
        self.lifetime.commit()
        try:
            self.server.close()
            CONTROL_SOCKET.unlink()
        except OSError:
            pass
        return False


class FisherApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.NON_UNIQUE)
        self.connect('activate', self._activate)

    def _activate(self, app):
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(Gdk.Display.get_default(), provider,
                                                  Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        FisherWindow(self).present()


if __name__ == '__main__':
    sys.exit(FisherApp().run([sys.argv[0]]))
