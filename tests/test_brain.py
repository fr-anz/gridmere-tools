"""State-machine checks with synthetic detector output and a fake clock."""
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gm_brain import Brain  # noqa: E402
from gm_vision import Button, GridCheck, Minigame  # noqa: E402

FIXED = {
    'cast_point': [900, 800], 'lead': 0.0, 'cast_jitter': 0,
    'hook_delay': [0.3, 0.3], 'reel_delay': [0.2, 0.2], 'dialog_delay': [0.5, 0.5],
    'recast_delay': [1.0, 1.0], 'steer_lag': [0, 0], 'key_hold': [0.1, 0.1],
    'solve_settle': 0.0, 'solve_watch': 3.0,
}


class FakeIO:
    def __init__(self):
        self.events = []

    def key_down(self, k): self.events.append(('down', k))
    def key_up(self, k): self.events.append(('up', k))
    def tap(self, k, seconds): self.events.append(('tap', k))
    def click_at(self, x, y): self.events.append(('click', x, y))
    def log(self, m): pass
    def notify(self, m): self.events.append(('notify',))
    def present(self): self.events.append(('present',))
    def restore(self): self.events.append(('restore',))

    def clicks(self):
        return [e for e in self.events if e[0] == 'click']


def game(fish, box_left, progress=0.4):
    return Minigame(500, 1400, 100, 150, (box_left, box_left + 100), fish, False, progress)


DIALOG = (Button(700, 700, 230, 20), Button(970, 700, 230, 20))
CAST = ('click', 900, 800)


class BrainTest(unittest.TestCase):
    def setUp(self):
        self.io = FakeIO()
        self.brain = Brain(dict(FIXED), self.io)

    def test_full_cycle(self):
        b, io = self.brain, self.io
        b.update('idle', None, 0.0)
        self.assertEqual(io.events[-1], CAST)                    # first cast is immediate
        b.update('bite', None, 5.0)
        b.update('bite', None, 5.2)
        self.assertNotIn(('tap', 'space'), io.events)           # still "reacting"
        b.update('idle', None, 5.31)                             # bars may already be gone
        self.assertEqual(io.events[-1], ('tap', 'space'))       # hook
        b.update('minigame', game(1200, 800), 6.0)
        self.assertEqual(io.events[-1], ('down', 'd'))          # fish is right of box
        b.update('minigame', game(600, 800), 6.1)
        self.assertEqual(io.events[-2:], [('up', 'd'), ('down', 'a')])
        b.update('minigame', game(850, 800), 6.2)
        self.assertEqual(io.events[-1], ('up', 'a'))            # centred: let go
        b.update('minigame', game(850, 800, progress=0.99), 7.0)
        self.assertNotEqual(io.events[-1], ('tap', 'space'))    # waits reel_delay
        b.update('minigame', game(850, 800, progress=0.99), 7.25)
        self.assertEqual(io.events[-1], ('tap', 'space'))       # reel in
        b.update('idle', None, 7.4)
        b.update('caught', DIALOG, 7.5)
        b.update('caught', DIALOG, 7.6)                          # settled: schedule click
        self.assertEqual(len(io.clicks()), 1)
        b.update('caught', DIALOG, 8.15)
        self.assertEqual(io.events[-1], ('click', 1085, 720))   # Keep
        self.assertEqual(b.catches, 1)
        b.update('idle', None, 8.4)                              # dialog closing...
        b.update('idle', None, 8.8)                              # ...gone for 0.6 s
        b.update('idle', None, 9.5)
        self.assertEqual(len(io.clicks()), 2)                    # recast not yet
        b.update('idle', None, 9.9)
        self.assertEqual(io.events[-1], CAST)

    def test_sell_choice(self):
        self.brain.cfg['dialog_choice'] = 'sell'
        for t in (0, 0.1, 0.7):
            self.brain.update('caught', DIALOG, t)
        self.assertEqual(self.io.events[-1], ('click', 815, 720))
        self.assertEqual((self.brain.catches, self.brain.sold), (1, 1))

    def test_sliding_dialog_waits(self):
        moved = (Button(650, 690, 230, 20), Button(920, 690, 230, 20))
        for t, d in ((0, moved), (0.1, DIALOG), (0.4, moved), (0.7, DIALOG)):
            self.brain.update('caught', d, t)
        self.assertFalse(self.io.clicks())

    def test_flickering_dialog_still_clicked_once_settled(self):
        b, io = self.brain, self.io
        b.update('minigame', game(850, 800), 0.0)
        b.update('idle', None, 0.1)
        for t in (0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1.0):
            b.update('idle' if t in (0.4, 0.7) else 'caught', DIALOG, t)
        self.assertEqual(b.catches, 1)
        self.assertEqual(io.clicks(), [('click', 1085, 720)])
        self.assertEqual(b.mode, 'dialog')

    def test_item_dialog_clicks_nice_and_recasts(self):
        b, io = self.brain, self.io
        nice = Button(102, 292, 228, 20)
        b.update('minigame', game(850, 800, progress=0.99), 0.0)
        b.update('idle', None, 0.5)
        for t in (0.8, 0.9, 1.5):
            b.update('item', nice, t)
        self.assertEqual(io.events[-1], ('click', 216, 312))
        self.assertEqual((b.items, b.catches), (1, 0))
        b.update('idle', None, 1.8)
        b.update('idle', None, 2.5)
        b.update('idle', None, 3.6)
        self.assertEqual(io.events[-1], CAST)

    def test_quick_check_pauses_and_releases(self):
        b, io = self.brain, self.io
        b.update('minigame', game(1200, 800), 1.0)
        b.update('quick_check', None, 1.1)
        self.assertIn(('up', 'd'), io.events)
        self.assertEqual(b.mode, 'watching')       # reading it before giving up
        b.update('quick_check', None, 1.5)
        self.assertNotIn(('notify',), io.events)    # no nagging while it reads
        b.update('quick_check', None, 4.2)         # watch expired: hand it over
        self.assertIn(('notify',), io.events)
        self.assertIn(('present',), io.events)                 # game brought to the user
        b.update('quick_check', None, 4.5)
        self.assertEqual(io.events.count(('present',)), 1)       # only once per check
        n = len(io.events)
        b.update('idle', None, 5.5)                              # still waiting to resume
        self.assertEqual(len(io.events), n)
        b.update('idle', None, 6.6)                              # gone 2 s: put the game back
        self.assertEqual(io.events[-1], ('restore',))
        b.update('idle', None, 7.7)                              # then recast after the delay
        self.assertEqual(io.events[-1], CAST)

    def test_lost_fish_recasts(self):
        b, io = self.brain, self.io
        b.update('minigame', game(1200, 800), 1.0)
        b.update('idle', None, 1.1)
        b.update('idle', None, 5.2)
        self.assertEqual(b.losses, 0)                            # dialogs can take a while
        b.update('idle', None, 9.2)                              # result timeout
        self.assertEqual(b.losses, 1)
        b.update('idle', None, 10.3)
        self.assertEqual(io.events[-1], CAST)

    def test_slow_dialog_after_loss_counts_as_catch(self):
        b = self.brain
        b.update('minigame', game(850, 800), 1.0)
        b.update('idle', None, 1.1)
        b.update('idle', None, 9.2)                              # declared lost
        b.update('caught', DIALOG, 10.0)                         # ...then the dialog shows
        self.assertEqual((b.losses, b.catches), (0, 1))
        b.update('idle', None, 10.7)
        b.update('caught', DIALOG, 11.0)
        self.assertEqual((b.losses, b.catches), (0, 2))

    def test_bite_timeout_recasts(self):
        b, io = self.brain, self.io
        b.update('idle', None, 0)
        b.update('idle', None, 61)
        b.update('idle', None, 62.1)
        self.assertEqual(io.clicks(), [CAST, CAST])

    def test_bite_ignored_right_after_cast(self):
        b, io = self.brain, self.io
        b.update('idle', None, 0)
        b.update('bite', None, 0.5)
        b.update('bite', None, 1.0)
        self.assertNotIn(('tap', 'space'), io.events)

    def test_humanized_timing_varies(self):
        cfg = dict(FIXED, cast_jitter=10, hook_delay=[0.25, 0.55])
        hooks, casts = [], set()
        for seed in range(20):
            io = FakeIO()
            b = Brain(cfg, io, rng=random.Random(seed))
            b.update('idle', None, 0)
            casts.add(io.clicks()[0][1:])
            b.update('bite', None, 2.0)
            t = 2.0
            while ('tap', 'space') not in io.events:
                t += 0.01
                b.update('bite', None, t)
            hooks.append(t - 2.0)
        self.assertTrue(all(0.25 <= h <= 0.57 for h in hooks))
        self.assertGreater(max(hooks) - min(hooks), 0.1)
        self.assertGreater(len(casts), 10)
        self.assertTrue(all(abs(x - 900) <= 10 and abs(y - 800) <= 10 for x, y in casts))


TYPE_PLAN = {'kind': 'type', 'text': '27', 'box': (693, 572), 'submit': (687, 650)}


class Solving(unittest.TestCase):
    """The Quick check solver drives the same input interface as fishing."""

    def setUp(self):
        self.io = FakeIO()
        self.plans = []

        def solve(frame, state, data):
            return self.plans.pop(0) if self.plans else None

        cfg = dict(FIXED, solve_delay=[0.5, 0.5], type_gap=[0.1, 0.1])
        self.brain = Brain(cfg, self.io, rng=random.Random(1), solve=solve)

    def test_types_the_answer_then_resumes(self):
        b, io = self.brain, self.io
        self.plans.append(TYPE_PLAN)
        b.update('quick_check', DIALOG, 10.0, frame=object())
        self.assertEqual(b.mode, 'solving')
        b.update('quick_check', DIALOG, 10.4, frame=object())     # still waiting
        self.assertFalse(io.clicks())
        b.update('quick_check', DIALOG, 10.5, frame=object())     # click the box
        self.assertEqual(io.events[-1], ('click', 693, 572))
        b.update('quick_check', DIALOG, 10.6, frame=object())
        self.assertEqual(io.events[-1], ('tap', '2'))
        b.update('quick_check', DIALOG, 10.71, frame=object())
        self.assertEqual(io.events[-1], ('tap', '7'))
        b.update('quick_check', DIALOG, 10.82, frame=object())    # submit
        self.assertEqual(io.events[-1], ('click', 687, 650))
        self.assertEqual(b.mode, 'solving')
        b.update('idle', None, 11.0)                              # check closed
        self.assertEqual(b.mode, 'cast')
        b.update('idle', None, 12.1)
        self.assertEqual(io.events[-1], CAST)

    def test_clicks_a_picture_answer(self):
        b, io = self.brain, self.io
        self.plans.append({'kind': 'click', 'point': (300, 300)})
        b.update('quick_check', DIALOG, 5.0, frame=object())
        b.update('quick_check', DIALOG, 5.49, frame=object())
        self.assertFalse(io.clicks())
        b.update('quick_check', DIALOG, 5.5, frame=object())
        self.assertEqual(io.events[-1], ('click', 300, 300))
        b.update('idle', None, 6.0)
        self.assertEqual(b.mode, 'cast')

    def test_retries_once_then_hands_over(self):
        b, io = self.brain, self.io
        self.plans.append(TYPE_PLAN)
        self.plans.append({'kind': 'click', 'point': (30, 30)})
        b.update('quick_check', DIALOG, 10.0, frame=object())
        for t in (10.5, 10.6, 10.71, 10.82):                     # first answer played
            b.update('quick_check', DIALOG, t, frame=object())
        for t in (11.5, 12.5, 14.8):                              # still there, within grace
            b.update('quick_check', DIALOG, t, frame=object())
        self.assertEqual(io.events.count(('click', 30, 30)), 0)
        b.update('quick_check', DIALOG, 14.9, frame=object())     # grace over: retry
        b.update('quick_check', DIALOG, 15.4, frame=object())
        self.assertEqual(io.events[-1], ('click', 30, 30))
        for t in (16.0, 18.0, 19.3):                              # still there after retry
            b.update('quick_check', DIALOG, t, frame=object())
        self.assertEqual(b.mode, 'solving')
        b.update('quick_check', DIALOG, 19.5, frame=object())     # give up
        self.assertEqual(b.mode, 'paused')
        self.assertIn(('present',), io.events)
        self.assertIn(('notify',), io.events)
        b.update('idle', None, 20.0)                              # human answered it
        b.update('idle', None, 21.6)
        self.assertEqual(io.events[-1], ('restore',))

    def test_unsolvable_check_watches_then_falls_back_to_the_human(self):
        b, io = self.brain, self.io
        b.update('quick_check', DIALOG, 1.0, frame=object())
        self.assertEqual(b.mode, 'watching')       # still sliding in: keep reading
        self.assertNotIn(('notify',), io.events)
        for t in (1.4, 2.2, 4.1):                  # will not parse, watch expires
            b.update('quick_check', DIALOG, t, frame=object())
        self.assertEqual(b.mode, 'paused')
        self.assertIn(('present',), io.events)
        self.assertIn(('notify',), io.events)
        self.assertNotIn(('restore',), io.events)
        b.update('idle', None, 5.0)
        b.update('idle', None, 6.2)
        self.assertEqual(io.events[-1], ('restore',))

    def test_mid_slide_check_solves_once_it_settles(self):
        b, io = self.brain, self.io
        b.update('quick_check', DIALOG, 1.0, frame=object())   # unreadable frame
        self.assertEqual(b.mode, 'watching')
        self.plans.append(TYPE_PLAN)                            # next frame reads
        b.update('quick_check', DIALOG, 1.4, frame=object())
        self.assertEqual(b.mode, 'solving')
        b.update('idle', None, 4.0)
        self.assertEqual(b.mode, 'cast')

    def test_replaced_check_gets_a_fresh_click_not_the_stale_one(self):
        b, io = self.brain, self.io
        self.plans.append({'kind': 'click', 'point': (300, 300)})
        self.plans.append({'kind': 'click', 'point': (400, 400)})
        b.update('quick_check', (100, 100, 500, 300), 10.0, frame=object())
        b.update('quick_check', (100, 100, 500, 300), 10.5, frame=object())
        self.assertEqual(io.events[-1], ('click', 300, 300))   # answered check 1
        # a new check appears somewhere else before the old click's plan drains
        b.update('quick_check', (700, 200, 500, 300), 10.6, frame=object())
        self.assertEqual(io.events[-1], ('click', 300, 300))   # no stray click!
        self.assertEqual(b.mode, 'solving')
        b.update('quick_check', (700, 200, 500, 300), 11.1, frame=object())
        self.assertEqual(io.events[-1], ('click', 400, 400))  # fresh plan clicked
        b.update('idle', None, 11.3)
        self.assertEqual(b.mode, 'cast')

    def test_sliding_panel_holds_the_click_until_it_settles(self):
        b, io = self.brain, self.io
        self.plans.append({'kind': 'click', 'point': (300, 300)})
        b.update('quick_check', (100, 100, 500, 300), 10.0, frame=object())
        b.update('quick_check', (106, 104, 500, 300), 10.5, frame=object())  # sliding
        self.assertFalse(io.clicks())                        # hold fire
        b.update('quick_check', (106, 104, 500, 300), 10.6, frame=object())  # settled
        self.assertEqual(io.events[-1], ('click', 300, 300))

    def test_solve_settle_waits_for_zoom_and_fade_before_solving(self):
        calls = []

        def spy_solve(frame, state, data):
            calls.append(data)
            return {'kind': 'click', 'point': (300, 300), 'fish': 3}

        cfg = dict(FIXED, solve_settle=1.0, solve_watch=4.0, solve_delay=[0.2, 0.2])
        io = FakeIO()
        b = Brain(cfg, io, rng=random.Random(1), solve=spy_solve)
        b.update('quick_check', (120, 110, 576, 332), 10.0, frame=object())
        self.assertEqual(b.mode, 'watching')
        self.assertEqual(calls, [])
        b.update('quick_check', (100, 100, 554, 320), 10.3, frame=object())  # still zooming
        self.assertEqual(calls, [])
        b.update('quick_check', (100, 100, 554, 320), 11.2, frame=object())  # only 0.9 s stable
        self.assertEqual(calls, [])
        b.update('quick_check', (100, 100, 554, 320), 11.35, frame=object())  # settled >= 1.0 s
        self.assertEqual(calls, [(100, 100, 554, 320)])
        self.assertEqual(b.mode, 'solving')
        b.update('quick_check', (100, 100, 554, 320), 11.6, frame=object())
        self.assertEqual(io.events[-1], ('click', 300, 300))

    def test_clicks_a_grid_check_answer(self):
        b, io = self.brain, self.io
        grid = GridCheck(canvas=(603, 471, 373, 177), buttons=())
        self.plans.append({'kind': 'click', 'point': (1165, 683), 'part': 'Top right'})
        b.update('quick_check', grid, 10.0, frame=object())
        self.assertEqual(b.mode, 'solving')
        b.update('quick_check', grid, 10.5, frame=object())
        self.assertEqual(io.events[-1], ('click', 1165, 683))
        b.update('idle', None, 10.7)
        self.assertEqual(b.mode, 'cast')


if __name__ == '__main__':
    unittest.main()
