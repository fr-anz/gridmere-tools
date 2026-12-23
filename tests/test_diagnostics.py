from datetime import datetime
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from bench import check_events
from gridmere_fisher.diagnostics import MinigameRecorder, save_failure_event
from gridmere_fisher.vision import Minigame

FIX = Path(__file__).parent / 'fixtures'


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.frame = np.arange(300, dtype=np.uint8).reshape(10, 10, 3)

    def test_png_rotation(self):
        for name in ('caught', 'item', 'quick_check'):
            folder = self.root / name
            folder.mkdir()
            (folder / 'old.png').write_bytes(b'old')
        paths = [save_failure_event(self.frame, 'failed_check', self.root, 2, 'retry')
                 for _ in range(3)]
        self.assertEqual(sorted(paths[-1].parent.glob('*.png')), paths[1:])
        self.assertRegex(paths[-1].name, r'^\d{8}-\d{6}\.\d{6}-failed_check_retry\.png$')
        np.testing.assert_array_equal(cv2.imread(str(paths[-1])), self.frame)
        self.assertEqual(len(list(self.root.glob('*/old.png'))), 3)
        self.assertIsNone(save_failure_event(self.frame, 'lost', paths[-1]))

    @patch('gridmere_fisher.diagnostics._last_dt', None)
    @patch('gridmere_fisher.diagnostics.datetime')
    def test_lost_rotation_with_frozen_clock(self, clock):
        clock.now.return_value = datetime(2026, 1, 2, 3, 4, 5, 123456)
        recorder = MinigameRecorder()
        game = Minigame(0, 100, 0, 5, None, None, False, .78)
        recorder.record(self.frame, game, 0)
        recorder.record(self.frame, game, .25)

        old = save_failure_event(self.frame, 'lost', self.root)
        first, second = recorder.dump_lost(self.root, keep=2)

        self.assertEqual(old.name, '20260102-030405.123456-lost.png')
        self.assertEqual(first.name, '20260102-030405.123457-lost_01.png')
        self.assertLess(old.name, first.name)
        self.assertLess(first.name, second.name)
        self.assertFalse(old.exists())
        self.assertEqual(sorted(old.parent.glob('*.png')), [first, second])

    def test_record_and_dump(self):
        recorder = MinigameRecorder(2)
        game = Minigame(0, 100, 0, 5, None, None, False, .78)
        recorder.record(self.frame, game, 0)
        game = Minigame(0, 100, 0, 5, (0, 10), 0, True, .42)
        for now in (.1, .25, .5):
            recorder.record(self.frame, game, now)
        self.frame.fill(0)
        self.assertEqual([t for t, _, _ in recorder.buffer], [.25, .5])
        self.assertEqual(recorder.last_progress, .42)
        self.assertTrue(recorder.last_in_box)
        self.assertEqual(recorder.summary(),
                         'duration=0.5s, max_bar=78%, frames=4, no_fish=1, no_box=1')
        self.assertEqual(recorder.summary(4.2),
                         'duration=4.2s, max_bar=78%, frames=4, no_fish=1, no_box=1')
        old = save_failure_event(self.frame, 'lost', self.root)
        first, second = recorder.dump_lost(self.root, keep=2)
        self.assertFalse(old.exists())
        self.assertEqual(first.name.replace('_01.png', '_02.png'), second.name)
        self.assertTrue(cv2.imread(str(second)).any())
        recorder.reset()
        self.assertIsNone(recorder.started_at)
        self.assertEqual(recorder.frames, 0)
        self.assertEqual(recorder.dump_lost(self.root), [])


class ReplayTests(unittest.TestCase):
    def test_fixtures(self):
        idle, grid = check_events.evaluate_paths([FIX / 'idle.jpg', FIX / 'grid_odd_one_out.jpg'])
        self.assertEqual(idle['state'], 'idle')
        self.assertIsNone(idle['result'])
        self.assertEqual(grid['state'], 'quick_check')
        self.assertEqual(grid['result']['kind'], 'click')
        self.assertEqual(len(grid['result']['point']), 2)

    def test_strict_filtered_json(self):
        with patch.object(check_events.solver, 'solve', return_value=None), \
                patch('sys.stdout', new_callable=io.StringIO) as output:
            code = check_events.main(['--strict', '--json', '--failures-only',
                                      str(FIX / 'idle.jpg'), str(FIX / 'grid_odd_one_out.jpg')])
        self.assertEqual(code, 1)
        report = json.loads(output.getvalue())
        self.assertEqual(len(report['results']), 1)
        self.assertEqual(report['summary'], dict(total=2, solved=0, unsolved=1, non_quick_check=1))
