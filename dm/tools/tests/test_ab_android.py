#!/usr/bin/env python3
# scripts/ab_android.py without a phone: the capture lines it parses (the replay's vka_ctl.c format), the A B B A order, the comparison and its advice, and whole runs
# against a simulated game that answers the control lines as the replay does: a switch that makes recording faster is found faster, one that changes nothing is "same",
# a switch the replay calls restart-only and one it never answers stop that switch's A/B, and every switch is cleared again at the end.
import contextlib
import importlib.util
import io
import random
import re
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('ab_android', REPO / 'scripts/ab_android.py')
ab = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ab)


def cap_line(frame, ms, rec, gpu, draws=8000):
    # The replay's line, as vka_ctl.c cap_line writes it
    return (f'[vk] ctl: capture frame {frame}: {ms:.2f} ms, {draws} draws (0 skipped), 12 dispatches, 90 render passes, 250 full barriers, 40 clears / copies, '
            f'3 submissions; recording {rec:.2f} ms, GPU {gpu:.2f} ms')


class FakePhone(ab.Phone):
    """A game that answers DM_CTL lines as the replay does. effects: switch -> (value -> recording ms added); restart: switches the replay calls restart-only;
    silent: switches it never answers (a misspelt one)."""

    def __init__(self, effects=None, restart=(), silent=(), draws_by=None, seed=7):
        super().__init__('adb', None, 'dev.nxnative.android')
        self.effects, self.restart, self.silent, self.draws_by = effects or {}, set(restart), set(silent), draws_by or {}
        self.env, self.pending, self.frame, self.sent = {}, [], 1000, []
        self.rng = random.Random(seed)

    def send(self, line):
        self.sent.append(line)
        if line.startswith('env '):
            key, _, val = line[4:].partition('=')
            if key in self.silent:
                return
            if val:
                self.env[key] = val
            else:
                self.env.pop(key, None)
            kind = 'restart only: takes effect at the next start' if key in self.restart else 'live'
            self.pending.append(f'DM_CTL: env {key}={val}')
            self.pending.append(f'[vk] ctl: env {key}={val} applied at frame {self.frame} ({kind})')
        elif line.startswith('capture '):
            n = int(line.split()[1])
            self.pending.append(f'[vk] ctl: capture of frames {self.frame}-{self.frame + n - 1} begins')
            for _ in range(n):
                rec = 20.0 + self.rng.gauss(0, 0.4)
                for key, by in self.effects.items():
                    rec += by.get(self.env.get(key), 0.0)
                draws = 8000
                for key, by in self.draws_by.items():
                    draws = by.get(self.env.get(key), draws)
                self.pending.append(cap_line(self.frame, 33.3 + self.rng.gauss(0, 0.2), rec, 12.0 + self.rng.gauss(0, 0.3), draws))
                self.frame += 1
            self.pending.append('[vk] ctl: capture done')
        elif line == 'screenshot':
            self.pending.append(f'[vk] ctl: screenshot of frame {self.frame}, 1920x1080 → /sdcard/shot-{self.frame}.png')

    def new_lines(self):
        out, self.pending = self.pending, []
        return out

    def pull(self, remote, local):
        Path(local).write_bytes(b'png')


class Parse(unittest.TestCase):
    def test_capture_lines(self):
        lines = ['[vk] something else', cap_line(5, 33.33, 21.5, 14.25), cap_line(6, 16.7, 9.0, -1.0).replace('GPU -1.00', 'GPU -1.00')]
        caps = ab.parse_captures(lines)
        self.assertEqual(len(caps), 2)
        self.assertEqual(caps[0]['frame'], 5)
        self.assertEqual(caps[0]['draws'], 8000)
        self.assertEqual(caps[0]['passes'], 90)
        self.assertAlmostEqual(caps[0]['recording'], 21.5)
        self.assertAlmostEqual(caps[0]['gpu'], 14.25)
        self.assertIsNone(caps[1]['gpu'], 'GPU -1: not in yet')

    def test_format_matches_the_replay(self):
        # The regex against the format string in vka_ctl.c itself, so a change there shows here
        src = (REPO / 'dm/gfx/vk_android/vka_ctl.c').read_text(encoding='utf-8')
        m = re.search(r'VLOG\("(ctl: capture frame [^"]*)"', src)
        self.assertIsNotNone(m)
        fmt = m.group(1).replace('%llu', '7').replace('%.2f', '1.50')
        self.assertTrue(ab.CAP.search(fmt), fmt)
        self.assertIn('ctl: env %s=%s applied at frame', src, 'the line set_switch waits for')
        self.assertIn('ctl: screenshot of frame %llu, %dx%d → %s', src)
        self.assertIn('ctl: capture done', src)

    def test_order(self):
        self.assertEqual(ab.order(1), ['A', 'B'])
        self.assertEqual(ab.order(3), ['A', 'B', 'B', 'A', 'A', 'B'])


class Compare(unittest.TestCase):
    def frames(self, rec, n=100, sd=0.3, seed=1, draws=8000):
        rng = random.Random(seed)
        return [{'ms': 33.3, 'recording': rec + rng.gauss(0, sd), 'gpu': 12.0 + rng.gauss(0, sd), 'draws': draws} for _ in range(n)]

    def test_faster_slower_same(self):
        a = self.frames(20.0, seed=1)
        self.assertEqual(ab.compare(a, self.frames(18.0, seed=2))['recording']['verdict'], 'faster')
        self.assertEqual(ab.compare(a, self.frames(22.0, seed=3))['recording']['verdict'], 'slower')
        self.assertEqual(ab.compare(a, self.frames(20.0, seed=4))['recording']['verdict'], 'same')
        self.assertEqual(ab.compare(a, self.frames(20.2, seed=5, sd=0.01))['recording']['verdict'], 'same', 'under 2 %: same even when it is certain')

    def test_scene_change(self):
        c = ab.compare(self.frames(20.0), self.frames(18.0, draws=6000))
        self.assertFalse(c['scene_same'])
        self.assertIn('scene changed', ab.advice('DM_VK_X', '1', None, c))

    def test_advice(self):
        a = self.frames(20.0, seed=1)
        fast = ab.compare(a, self.frames(18.0, seed=2))
        slow = ab.compare(a, self.frames(22.0, seed=3))
        self.assertTrue(ab.advice('DM_VK_INSTANCE', '1', None, fast).startswith('turn it on'))
        self.assertTrue(ab.advice('DM_VK_INSTANCE', '1', None, slow).startswith('keep it off'))
        self.assertTrue(ab.advice('DM_VK_DS_STORE', '0', None, slow).startswith('keep the default'), 'turning an on-by-default switch off was slower')
        self.assertTrue(ab.advice('DM_VK_DS_STORE', '0', None, fast).startswith('change the default'))
        self.assertEqual(ab.advice('DM_VK_X', '1', None, ab.compare(a, self.frames(20.0, seed=4))), 'no clear difference')

    def test_too_few_frames(self):
        self.assertIsNone(ab.compare(self.frames(20.0, n=3), self.frames(20.0, n=3))['recording'])


class Runs(unittest.TestCase):
    def run_ab(self, phone, plan, rounds=2):
        with tempfile.TemporaryDirectory() as d:
            res, ok = ab.run(phone, plan, frames=60, settle=10, rounds=rounds, shots=True, out=Path(d), say=lambda s: None, switch_timeout=0.5)
            shots = sorted(p.name for p in Path(d).iterdir())
        return res, ok, shots

    def test_finds_the_faster_switch(self):
        phone = FakePhone(effects={'DM_VK_INSTANCE': {'1': -3.0}, 'DM_VK_DS_STORE': {'0': +2.0}})
        plan = [('DM_VK_INSTANCE', '1', None, 'instanced'), ('DM_VK_DS_STORE', '0', None, 'depth store'), ('DM_VK_VIN_SKIP', '0', None, 'nothing')]
        res, ok, shots = self.run_ab(phone, plan)
        self.assertTrue(ok)
        by = {r['switch']: r for r in res}
        self.assertEqual(res[0]['switch'], '(noise)')
        self.assertEqual(by['(noise)']['compare']['recording']['verdict'], 'same')
        self.assertEqual(by['DM_VK_INSTANCE']['compare']['recording']['verdict'], 'faster')
        self.assertTrue(by['DM_VK_INSTANCE']['advice'].startswith('turn it on'))
        self.assertTrue(by['DM_VK_DS_STORE']['advice'].startswith('keep the default'))
        self.assertEqual(by['DM_VK_VIN_SKIP']['advice'], 'no clear difference')
        self.assertEqual(len(by['DM_VK_INSTANCE']['frames']['A']), 2 * 60, 'settling frames dropped')
        self.assertEqual(phone.env, {}, 'every switch cleared at the end')
        self.assertIn('DM_VK_INSTANCE-B.png', shots)
        self.assertIn('DM_VK_INSTANCE-A.png', shots)
        md = ab.report(res, {'when': 'now', 'phone': 'RP6', 'frames': 60, 'settle': 10, 'rounds': 2})
        self.assertIn('| DM_VK_INSTANCE | 1 (default unset) |', md)
        self.assertIn('- DM_VK_INSTANCE=1: instanced', md.split('## To make default')[1])
        self.assertNotIn('DM_VK_DS_STORE=0', md.split('## To make default')[1])

    def test_restart_only_and_silent_switches(self):
        phone = FakePhone(restart={'DM_VK_CLASSIC_RP'}, silent={'DM_VK_TYPO'})
        res, ok, _ = self.run_ab(phone, [('DM_VK_CLASSIC_RP', '1', None, 'classic'), ('DM_VK_TYPO', '1', None, 'typo')])
        self.assertFalse(ok)
        self.assertEqual(len(res), 3)

    def test_scene_that_moves(self):
        phone = FakePhone(draws_by={'DM_VK_INSTANCE': {'1': 5000}})
        res, _, _ = self.run_ab(phone, [('DM_VK_INSTANCE', '1', None, 'instanced')])
        self.assertIn('scene changed', res[1]['advice'])

    def test_presets_name_switches_the_code_reads(self):
        src = ''.join(p.read_text(encoding='utf-8', errors='replace') for p in (REPO / 'dm/gfx/vk_android').glob('*.[ch]'))
        for name, test, base, what in ab.PRESETS['rp6']:
            self.assertRegex(src, r'VKA_ENV\("' + name + r'"', f'{name}: read live with VKA_ENV')
            self.assertTrue(what)

    def test_switch_option_and_list(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(ab.main(['--switch', 'DM_VK_X=1', '--switch', 'DM_VK_Y=0/1', '--list']), 0)
        self.assertIn('DM_VK_Y=0 (default 1)', out.getvalue())
        with self.assertRaises(SystemExit):
            ab.main(['--switch', 'nonsense', '--list'])


if __name__ == '__main__':
    unittest.main()
