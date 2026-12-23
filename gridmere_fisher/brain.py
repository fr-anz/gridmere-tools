"""Decide Gridmere fishing inputs from classified frames.

The cycle is: cast (click the water) -> wait for the black-bar bite -> press the
catch key -> steer the box onto the fish with left/right until the catch bar is
full -> press the catch key -> answer the Fish Caught! dialog -> cast again.

Every step waits a random time drawn from a [min, max] range before acting, key
presses are held for a random length, and the cast spot is jittered, so the
rhythm varies like a person's. Set a range to [0, 0] to make that step instant.

`io` needs key_down(key), key_up(key), tap(key, seconds), click_at(x, y),
log(msg), notify(msg), and present()/restore() to bring the game to the user
for a Quick check and put it back afterwards. Keeping input behind that interface lets tests drive
the brain with synthetic frames and a fake clock.

Quick checks are answered by `solver` when `solve_checks` is on: the plan
it returns (type the sum's answer, or click a fish) is played back with the
same humanised timing as the rest of the macro. A check the solver cannot
read falls back to the old behaviour: pause, notify and bring the game up.
"""
import random

DEFAULT_CFG = {
    'left_key': 'a',
    'right_key': 'd',
    'catch_key': 'space',
    'cast_point': None,             # [x, y] in the game output's capture pixels
    'dialog_choice': 'keep',        # 'keep' or 'sell'
    'deadband': 14.0,               # px: hold still while the fish is this close to the box centre
    'lead': 0.06,                   # s: aim where the fish will be after this long
    'catch_at': 0.97,               # reel in once the bar reaches this fill
    'cast_settle': 1.5,             # s after casting before a bite can count
    'bite_timeout': 60.0,           # s without a bite before recasting
    'result_timeout': 8.0,          # s after the minigame ends to wait for the dialog
    'resume_after': 2.0,            # s after a Quick check closes before continuing
    'solve_checks': True,           # answer Quick checks automatically
    'solve_attempts': 2,            # give up and call the human after this many tries
    'solve_settle': 1.0,            # s the Quick check must hold still before solving
    'solve_watch': 4.0,             # s to keep reading a check that will not parse yet
    'solve_post_click_debounce': 0.6,  # s to ignore a closing panel's animation
    'solve_grace': 4.0,             # s to wait for a check to close after answering
    # Human-like timing ranges [min, max] in seconds.
    'hook_delay': [0.25, 0.55],     # bite seen -> press the hook key
    'reel_delay': [0.15, 0.45],     # bar full -> press the reel key
    'dialog_delay': [0.7, 1.6],     # Fish Caught! settled -> click Keep/Sell
    'recast_delay': [1.2, 3.0],     # dialog closed or fish lost -> cast again
    'steer_lag': [0.03, 0.08],      # minimum time between steering changes
    'key_hold': [0.06, 0.14],       # how long a tapped key or click is held
    'cast_jitter': 10,              # px: random offset around the cast spot
    'solve_delay': [0.15, 0.4],     # Quick check seen -> first click or key
    'type_gap': [0.07, 0.18],       # between the digits of a typed answer
}


def _default_solve(frame, state, data):
    from gridmere_fisher import solver                      # lazy: the GTK window runs without OpenCV
    return solver.solve(frame, state, data)


class Brain:
    def __init__(self, cfg, io, rng=None, solve=None):
        self.cfg = {**DEFAULT_CFG, **cfg}
        self.io = io
        self.rng = rng or random.Random()
        self.solve = solve or _default_solve
        self.mode = None
        self.since = 0.0
        self.due = None          # when the current mode's pending action fires
        self.done = False        # the current mode's action has fired
        self.held = None
        self.steer_at = -1e9
        self.steer_gap = 0.0
        self.reel_due = None
        self.last_tap = -1e9
        self.fish_hist = []
        self.dialog_at = None
        self.click_due = None
        self.dialog_clicks = 0
        self.dialog_seen = -1e9
        self.catches = 0
        self.items = 0
        self.sold = 0
        self.lost_at = -1e9
        self.kept = 0
        self.losses = 0
        self.checks_solved = 0
        self.checks_retried = 0
        self.checks_failed = 0
        self.consecutive_no_bites = 0
        self.started = False
        self.solve_queue = []        # [(due, kind, arg)] pending solver actions
        self.solve_attempt = 0
        self.solve_acted = -1e9      # when the last answer was sent
        self.solve_fired = False     # the bot actually sent its answer
        self.solve_data = None       # the check the current plan was read from
        self.last_data = None        # where the check sat on the previous frame
        self.watch_since = -1e9      # reading a check that would not parse yet
        self.watch_stable = -1e9     # when the check stopped moving or resizing

    # -- helpers -------------------------------------------------------------
    def _draw(self, name):
        lo, hi = self.cfg[name]
        return self.rng.uniform(lo, hi) if hi > lo else float(lo)

    def _enter(self, mode, now, note=None, delay=None):
        if mode == 'paused' and self.mode in ('watching', 'solving'):
            self.checks_failed += 1
        if mode != self.mode and note:
            self.io.log(note)
        self.mode, self.since, self.done = mode, now, False
        self.due = now + (self._draw(delay) if delay else 0.0)
        if mode != 'minigame':
            self._steer(None, now, force=True)
            self.fish_hist.clear()
            self.reel_due = None
        self.dialog_at = None

    def _steer(self, key, now, force=False):
        if key == self.held:
            return
        if not force and now - self.steer_at < self.steer_gap:
            return  # a person can't flip direction instantly
        if self.held is not None:
            self.io.key_up(self.held)
        if key is not None:
            self.io.key_down(key)
        self.held = key
        self.steer_at, self.steer_gap = now, self._draw('steer_lag')

    def _tap(self, key, now):
        self.io.tap(key, self._draw('key_hold'))
        self.last_tap = now

    def release_all(self):
        self._steer(None, 0, force=True)

    def resume(self, state, now):
        self.fish_hist.clear()
        if state == 'idle' and self.mode in ('bite', 'minigame', 'result'):
            self._enter('cast', now, None, 'recast_delay')

    # -- main entry ----------------------------------------------------------
    def update(self, state, data, now, frame=None):
        cfg = self.cfg
        if not self.started:
            self.started = True
            self._enter('cast', now)

        if state == 'quick_check':
            if self.mode not in ('solving', 'paused', 'watching'):
                self._start_solve(data, frame, now)
            elif self.mode == 'watching':
                self._watching(data, frame, now)
            elif self.mode == 'solving':
                self._solving(data, frame, now)
            else:
                self.since = now  # the resume timer restarts while the prompt stays up
            return
        if self.mode == 'watching':
            self._enter('cast', now, 'Quick check gone - resuming.', 'recast_delay')
        if self.mode == 'solving':
            if self.solve_fired:
                self.checks_solved += 1
                self._enter('cast', now, 'Quick check answered - resuming.', 'recast_delay')
            else:
                self._enter('cast', now,
                            'Quick check closed before the bot answered - resuming.',
                            'recast_delay')
            self.solve_queue = []
        if self.mode == 'paused':
            if now - self.since >= cfg['resume_after']:
                self.io.restore()  # send the game back where it was
                self._enter('cast', now, 'Quick check gone - resuming.', 'recast_delay')
            return

        if state in ('minigame', 'caught', 'item'):
            self.consecutive_no_bites = 0
        if state == 'minigame':
            if self.mode != 'minigame':
                self.lost_at = -1e9
                self._enter('minigame', now, 'Minigame started.')
            self._minigame(data, now)
            return
        if self.mode == 'minigame':
            self._enter('result', now)

        if state == 'caught':
            sell, keep = data
            choice = self.cfg['dialog_choice']
            self._answer(sell if choice == 'sell' else keep, choice.title(), 'Fish caught!', now)
            return
        if state == 'item':
            self._answer(data, 'Nice', 'Item on the line!', now)
            return
        if self.mode == 'dialog':
            # The dialog can miss a frame (pointer hovering a button, slide-in
            # animation); only treat it as closed once it stays gone.
            if now - self.dialog_seen < 0.6:
                return
            self._enter('cast', now, None, 'recast_delay')

        settling = self.mode == 'wait' and now - self.since < cfg['cast_settle']
        if state == 'bite' and self.mode in ('wait', 'cast') and not settling:
            self.consecutive_no_bites = 0
            self._enter('bite', now, 'Bite!', 'hook_delay')

        getattr(self, '_' + self.mode)(now)

    # -- modes ---------------------------------------------------------------
    def _cast(self, now):
        if now < self.due:
            return
        point = self.cfg['cast_point']
        if not point:
            self.io.log('No cast spot set - use "Pick cast spot".')
            self._enter('wait', now)
            return
        jitter = self.cfg['cast_jitter']
        x = round(point[0] + self.rng.uniform(-jitter, jitter))
        y = round(point[1] + self.rng.uniform(-jitter, jitter))
        self.io.click_at(x, y)
        self.io.log('Cast.')
        self._enter('wait', now)

    def _wait(self, now):
        if now - self.since >= self.cfg['bite_timeout']:
            self.consecutive_no_bites += 1
            self._enter('cast', now, 'No bite in time - recasting.', 'recast_delay')

    def _bite(self, now):
        if now < self.due:
            return
        if not self.done:
            self._tap(self.cfg['catch_key'], now)
            self.done = True
        elif now - self.last_tap >= 3.0:
            # Hooked but the minigame never appeared.
            self._enter('cast', now, 'Bite missed - recasting.', 'recast_delay')

    def _result(self, now):
        if now - self.since >= self.cfg['result_timeout']:
            self.losses += 1
            self.lost_at = now
            self._enter('cast', now, 'Fish got away - recasting.', 'recast_delay')

    def _paused(self, now):
        pass

    # -- quick checks --------------------------------------------------------
    def _start_solve(self, data, frame, now):
        """A Quick check appeared: answer it, or hand it to the human."""
        self.watch_since = now
        self.watch_stable = now
        self.last_data = data
        if self.cfg.get('solve_settle', 0.0) > 0:
            self._enter('watching', now, 'Quick check on screen - reading it.')
            return
        plan = self.solve(frame, 'quick_check', data) if self.cfg.get('solve_checks') else None
        if plan is None:
            # The panel is usually still sliding in when first seen, and its
            # title only reads once it settles: keep reading instead of
            # calling the human on a half-arrived frame.
            self._enter('watching', now, 'Quick check on screen - reading it.')
            return
        self._plan_found(plan, data, now)

    def _plan_found(self, plan, data, now):
        if plan['kind'] == 'type':
            what = f'typing {plan["text"]}'
        elif 'part' in plan:
            what = f'clicking {plan["part"]} {plan["point"]}'
        else:
            what = f'clicking {plan["point"]} (best of {plan.get("fish", "?")} fish)'
        note = f'Quick check on screen - solving: {what}.'
        if self.mode == 'solving':
            self.io.log(note)
        self._enter('solving', now, note)
        self.solve_attempt = 1
        self._queue_plan(plan, data, now)

    def _watching(self, data, frame, now):
        """The check will not read yet - give it time to settle on screen."""
        cfg = self.cfg
        moved = self._shift(self.last_data, data) > 4
        self.last_data = data
        if moved:
            self.watch_stable = now
        elif cfg.get('solve_checks') and now - self.watch_stable >= cfg.get('solve_settle', 0.0):
            # The first readable frame can arrive on the timeout tick.
            plan = self.solve(frame, 'quick_check', data)
            if plan is not None:
                self._plan_found(plan, data, now)
                return
        if now - self.watch_since >= cfg['solve_watch']:
            self._enter('paused', now,
                        'Quick check on screen - paused. Answer it in the game to continue.')
            self.io.notify('Gridmere Quick check: answer it to keep fishing.')
            self.io.present()

    def _queue_plan(self, plan, data, now):
        """Turn a solver plan into timed actions, humanised like everything else."""
        self.solve_data = data
        self.last_data = data
        self.solve_fired = False
        due = now + self._draw('solve_delay')
        queue = []
        if plan['kind'] == 'click':
            queue.append((due, 'click', plan['point']))
        elif plan['kind'] == 'type':
            queue.append((due, 'click', plan['box']))
            if self.solve_attempt > 1:
                due += self._draw('type_gap')
                queue.append((due, 'clear', None))
            for ch in str(plan['text']):
                due += self._draw('type_gap')
                queue.append((due, 'key', ch))
            due += self._draw('type_gap')
            queue.append((due, 'click', plan['submit']))
        self.solve_queue = queue

    @staticmethod
    def _anchor(d):
        """Where the check on screen sits: panel rect, grid canvas, or answer box."""
        if hasattr(d, 'canvas'):
            return d.canvas                           # 6-part grid canvas (x, y, w, h)
        if isinstance(d, tuple) and len(d) == 4:
            return d                                  # picture panel (x, y, w, h)
        if isinstance(d, tuple) and len(d) == 2 and hasattr(d[0], 'x'):
            return (d[0].x, d[0].y)                   # typed answer box
        return None                                  # title-only: no anchor

    def _shift(self, old, new):
        """How far the check moved or resized, in px (0 when it cannot be told)."""
        a, b = self._anchor(old), self._anchor(new)
        if a is None or b is None:
            return 0.0
        if len(a) != len(b):
            return float('inf')
        return float(max(abs(x - y) for x, y in zip(a, b)))

    def _closing_panel(self, data, now):
        if (self.solve_queue or not self.solve_fired or
                now - self.solve_acted >= self.cfg['solve_post_click_debounce']):
            return False
        # A separate panel elsewhere is already a new check, even during fade-out.
        a, b = self._anchor(self.solve_data), self._anchor(data)
        if a and b and len(a) == len(b) == 4:
            return (a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and
                    a[1] < b[1] + b[3] and b[1] < a[1] + a[3])
        return True

    def _solving(self, data, frame, now):
        cfg = self.cfg
        if self._shift(self.solve_data, data) > 15:
            if self._closing_panel(data, now):
                return
            # answered or expired, and a new check took its place: re-read it,
            # the queued clicks were aimed at the old one
            self.io.log('The Quick check on screen changed - re-reading it.')
            self.solve_queue = []
            self._start_solve(data, frame, now)
            return
        if self.solve_queue and self._shift(self.last_data, data) > 4:
            # the panel is still sliding in: clicking now would miss
            self.last_data = data
            return
        self.last_data = data
        while self.solve_queue and now >= self.solve_queue[0][0]:
            due, kind, arg = self.solve_queue.pop(0)
            if kind == 'click':
                self.io.click_at(*arg)
            elif kind == 'clear':
                self.io.key_down('ctrl')
                try:
                    self.io.tap('a', self._draw('key_hold'))
                finally:
                    self.io.key_up('ctrl')
                self.io.tap('backspace', self._draw('key_hold'))
            else:
                self.io.tap(str(arg), self._draw('key_hold'))
            self.solve_acted = now
            self.solve_fired = not self.solve_queue
        if self.solve_queue:
            return
        if now - self.solve_acted < cfg['solve_grace']:
            return  # the check may just be closing
        if self.solve_attempt < cfg['solve_attempts']:
            # still on screen: read it again (it may be a new check) and retry
            self.solve_attempt += 1
            plan = self.solve(frame, 'quick_check', data) if frame is not None else None
            if plan is not None:
                self.checks_retried += 1
                self.io.log(f'Quick check still up - retrying ({plan["kind"]}).')
                self._queue_plan(plan, data, now)
                return
        self._enter('paused', now,
                    'Could not answer the Quick check - answer it in the game.')
        self.io.notify('Gridmere Quick check: answer it to keep fishing.')
        self.io.present()

    def _minigame(self, game, now):
        cfg = self.cfg
        if game.progress >= cfg['catch_at']:
            if self.reel_due is None:
                self.reel_due = now + self._draw('reel_delay')
            if now >= self.reel_due and now - self.last_tap >= 0.4:
                self._steer(None, now, force=True)
                self._tap(cfg['catch_key'], now)
                self.io.log(f'Catch bar {game.progress:.0%} - reeling in.')
                return
        elif game.progress < cfg['catch_at'] - 0.05:
            self.reel_due = None  # the fish slipped; wait for the bar again

        centre = game.box_centre
        if game.fish is None or centre is None:
            return  # keep the current key for one unreadable frame
        self.fish_hist = [(t, x) for t, x in self.fish_hist if now - t <= 0.15] + [(now, game.fish)]
        target = game.fish
        (t0, x0), (t1, x1) = self.fish_hist[0], self.fish_hist[-1]
        if t1 > t0:
            target += (x1 - x0) / (t1 - t0) * cfg['lead']
        target = min(max(target, game.left), game.right)
        error = target - centre
        deadband = cfg['deadband']
        if deadband > 0 and getattr(game, 'width', 0) > 0:
            deadband *= max(0.5, min(2.5, game.width / 806.0))
        if error > deadband:
            self._steer(cfg['right_key'], now)
        elif error < -deadband:
            self._steer(cfg['left_key'], now)
        else:
            self._steer(None, now)

    def _answer(self, button, label, note, now):
        """Click `button` on a result dialog once it has settled."""
        where = button.centre
        self.dialog_seen = now
        if self.mode != 'dialog':
            late = self.mode in ('cast', 'wait') and now - self.lost_at < 6.0
            if late:
                self.losses -= 1
                self.lost_at = -1e9
            if label == 'Nice':
                self.items += 1
            else:
                self.catches += 1
            self._enter('dialog', now, note)
            self.dialog_at = None
            self.click_due = None
            self.dialog_clicks = 0
        # The dialog slides in: only schedule the click once it holds still.
        last, self.dialog_at = self.dialog_at, where
        if last is None:
            return
        if abs(last[0] - where[0]) > 3 or abs(last[1] - where[1]) > 3:
            self.click_due = None  # still sliding in
            return
        if self.click_due is None:
            self.click_due = now + self._draw('dialog_delay')
        if now >= self.click_due:
            self.io.click_at(*where)
            self.io.log(f'Clicked {label}.')
            if self.dialog_clicks == 0:
                self.sold += label == 'Sell'
                self.kept += label == 'Keep'
            self.dialog_clicks += 1
            self.click_due = now + 1.5  # click again if it is still open by then
