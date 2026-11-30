#!/usr/bin/env python3
"""A/B of the Vulkan replay's speed switches on a phone, in one running game (android/TESTING.md "A/B of speed switches").

Each switch is measured against its usual value in turn while the game keeps running in one scene: the switch is set live (DM_CTL "env KEY=VALUE", applied at the next
frame), a few frames settle, then the replay's per-frame lines ("capture") give each frame's time, recording time and GPU time. The windows go A B B A A B ... so a slow
drift (heat, the scene) falls on both sides alike. After each switch it is cleared again (back to the build's default). A first "noise" pair changes nothing: the spread
two identical windows show is what a real difference has to beat.

Before you start: the test app (dev.nxnative.android) is running a game on the phone, in a busy scene that stays the same (stand still in a level; the menu or a loading
screen measures nothing), and adb sees the phone. The game keeps running afterwards.

Usage: python scripts/ab_android.py [--preset rp6] [--switch KEY=TEST[/BASE]]... [--frames 120] [--settle 30] [--rounds 3] [--shots] [--out folder]
  --preset NAME   the switches to try (default rp6: the ones the Snapdragon 8 Gen 2 handhelds have not been measured with); --list prints them
  --switch K=V    a switch of your own: its test value, and /BASE when the build's default is not "unset" (repeatable; replaces the preset)
  --frames N      frames measured in each window (default 120); --settle S frames dropped after each change (default 30); --rounds R A/B pairs a switch (default 3)
  --shots         a screenshot of each switch at each value (first round), to see that the picture is the same
  --serial S      the phone (default: ANDROID_SERIAL or the only one); --pkg the app (default dev.nxnative.android); --adb the adb to use
Writes <out>/results.md (the table and what to make default) and results.json (every frame). Exit code 0 when every window gave frames, 1 otherwise.
"""
import argparse
import datetime
import json
import os
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path


# The switches worth a phone check on the Snapdragon 8 Gen 2 handhelds (Retroid Pocket 6, AYN Thor: Adreno 740), each with the value to try and the build's default.
# BASE None: the switch unset (the build's default). Every one is live (read with VKA_ENV, or applied from the next submission).
PRESETS = {
    'rp6': [
        # off by default, written and waiting for a phone
        ('DM_VK_INSTANCE', '1', None, 'repeated meshes drawn as one instanced draw (fewer draws to record)'),
        ('DM_VK_PUSH_DELTA', '1', None, 'push only the descriptors that changed since the last draw'),
        ('DM_VK_LRZ_TOUCH', '1', None, "Adreno's depth pre-test buffer kept valid across depth passes"),
        # on by default, never measured on a phone: the A/B is the switch turned off
        ('DM_VK_DS_STORE', '0', None, 'passes that only read depth skip writing it back'),
        ('DM_VK_BAR_KEEP', '0', None, 'game barriers between draws taken inside the pass instead of ending it'),
        ('DM_VK_BAR_NARROW', '0', None, 'barriers between compute dispatches narrowed to compute'),
        ('DM_VK_VIN_SKIP', '0', None, 'vertex input state kept while it is unchanged'),
        ('DM_VK_DRV_STAMP', '0', None, "driver constant blocks reused while nothing they come from changed"),
        ('DM_VK_GW_SORT_KEEP', '0', None, 'the image list kept sorted between submissions'),
        ('DM_VK_ENC_TAIL', '0', None, "the command encoder's progress published in batches"),
        ('DM_VK_REPLAY_NICE', '0', None, 'the recording thread at a higher priority'),
    ],
}

CAP = re.compile(r'ctl: capture frame (\d+): ([\d.]+) ms, (\d+) draws \((\d+) skipped\), (\d+) dispatches, (\d+) render passes, (\d+) full barriers, '
                 r'(\d+) clears / copies, (\d+) submissions; recording ([\d.]+) ms, GPU (-?[\d.]+) ms')
FIELDS = ('frame', 'ms', 'draws', 'skipped', 'dispatches', 'passes', 'barriers', 'ops', 'submissions', 'recording', 'gpu')
METRICS = (('ms', 'frame time'), ('recording', 'recording (CPU)'), ('gpu', 'GPU'))


def parse_captures(lines):
    """The capture lines among log lines, as dicts (GPU -1 when the GPU time was not in yet: None)."""
    out = []
    for ln in lines:
        m = CAP.search(ln)
        if not m:
            continue
        v = m.groups()
        r = {k: (float(x) if k in ('ms', 'recording', 'gpu') else int(x)) for k, x in zip(FIELDS, v)}
        if r['gpu'] < 0:
            r['gpu'] = None
        out.append(r)
    return out


def order(rounds):
    """The windows' order for one switch: A B B A A B B A ..., `rounds` of each."""
    seq = []
    for i in range(rounds):
        seq += ['A', 'B'] if i % 2 == 0 else ['B', 'A']
    return seq


def pct(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    k = (len(xs) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def median_diff_ci(a, b, n=2000, seed=1):
    """The difference of medians b - a and its 95 % bootstrap interval."""
    rng = random.Random(seed)
    d = statistics.median(b) - statistics.median(a)
    ds = sorted(statistics.median(rng.choices(b, k=len(b))) - statistics.median(rng.choices(a, k=len(a))) for _ in range(n))
    return d, ds[int(0.025 * n)], ds[int(0.975 * n) - 1]


def compare(a_frames, b_frames, min_rel=0.02):
    """Per metric: medians, p90s, the difference and a verdict for B against A (lower is better): 'faster', 'slower' or 'same' (the interval holds 0, or the
    difference is under min_rel of A's median). Also whether the scene stayed the same (draws within 10 %)."""
    res = {}
    for key, _ in METRICS:
        a = [f[key] for f in a_frames if f[key] is not None]
        b = [f[key] for f in b_frames if f[key] is not None]
        if len(a) < 5 or len(b) < 5:
            res[key] = None
            continue
        d, lo, hi = median_diff_ci(a, b)
        ma = statistics.median(a)
        clear = (lo > 0 or hi < 0) and abs(d) >= min_rel * ma
        res[key] = {'a': ma, 'b': statistics.median(b), 'a_p90': pct(a, 0.9), 'b_p90': pct(b, 0.9), 'diff': d, 'lo': lo, 'hi': hi,
                    'verdict': ('faster' if d < 0 else 'slower') if clear else 'same'}
    da = statistics.median([f['draws'] for f in a_frames]) if a_frames else 0
    db = statistics.median([f['draws'] for f in b_frames]) if b_frames else 0
    res['scene_same'] = bool(da) and abs(db - da) <= 0.1 * da
    res['draws'] = (da, db)
    return res


def advice(name, test, base, cmp):
    """What the A/B says to do with the switch, in a line."""
    rec, gpu = cmp.get('recording'), cmp.get('gpu')
    verdicts = [m['verdict'] for m in (cmp.get('ms'), rec, gpu) if m]
    if not cmp.get('scene_same'):
        return 'the scene changed between windows (draws differ): run it again standing still'
    if 'slower' in verdicts and 'faster' not in verdicts:
        good = False
    elif 'faster' in verdicts and 'slower' not in verdicts:
        good = True
    else:
        return 'no clear difference' if not verdicts or set(verdicts) == {'same'} else 'mixed: faster on one side, slower on the other; look at the numbers'
    default_off = base is None and test != '0'   # the A/B turned on a switch that is off by default
    if default_off:
        return f'turn it on by default ({name}={test} was faster)' if good else f'keep it off ({name}={test} was slower)'
    return f'change the default to {test} ({name}={test} was faster)' if good else f'keep the default (turning it to {test} was slower)'


# ---------- The phone ----------
def find_adb(given):
    if given:
        return given
    if shutil.which('adb'):
        return 'adb'
    for root in (os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT'), str(Path.home() / 'AppData/Local/Android/Sdk'), str(Path.home() / 'Library/Android/sdk'),
                 str(Path.home() / 'Android/Sdk')):
        if root:
            for exe in ('adb.exe', 'adb'):
                p = Path(root) / 'platform-tools' / exe
                if p.exists():
                    return str(p)
    sys.exit('error: adb not found: install Android platform-tools or pass --adb')


class Phone:
    """The game on the phone through adb: control lines into ctl.txt, the run's log read from the line after the last one seen."""

    def __init__(self, adb, serial, pkg):
        self.base = [adb] + (['-s', serial] if serial else [])
        self.files = f'/sdcard/Android/data/{pkg}/files'
        self.pkg = pkg
        self.log = ''
        self.seen = 0

    def sh(self, cmd, check=True):
        r = subprocess.run(self.base + ['shell', cmd], capture_output=True, text=True, encoding='utf-8', errors='replace')
        if check and r.returncode:
            raise RuntimeError(f'adb shell {cmd!r}: {r.stderr.strip() or r.stdout.strip()}')
        return r.stdout.replace('\r', '')

    def start(self):
        if not self.sh(f'pidof {self.pkg}:game', check=False).strip():
            sys.exit(f'error: the game ({self.pkg}:game) is not running: start it and go to a busy scene first')
        self.log = self.sh(f'ls -t {self.files}/logs/*.log 2>/dev/null | head -1', check=False).strip()
        if not self.log:
            sys.exit(f'error: no log in {self.files}/logs')
        self.seen = int(self.sh(f"wc -l < '{self.log}'").strip() or 0)

    def send(self, line):
        if "'" in line:
            raise ValueError('a control line cannot hold a single quote')
        self.sh(f"f={self.files}/ctl.txt; echo '{line}' >> $f; chmod 666 $f 2>/dev/null; true")

    def new_lines(self):
        out = self.sh(f"tail -n +{self.seen + 1} '{self.log}'")
        lines = out.split('\n')
        if lines and lines[-1] == '':
            lines.pop()
        self.seen += len(lines)
        return lines

    def wait_for(self, pattern, timeout):
        """Log lines up to the first matching one (None at the timeout); every line read is returned with it."""
        got, t0, rx = [], time.time(), re.compile(pattern)
        while time.time() - t0 < timeout:
            new = self.new_lines()
            got += new
            if any(rx.search(ln) for ln in new):
                return got
            time.sleep(0.25)
        return None

    def pull(self, remote, local):
        subprocess.run(self.base + ['pull', remote, str(local)], capture_output=True)


def set_switch(phone, key, value, timeout=15):
    """Sets (or with None clears) a switch and waits until it is applied: the replay's line for its own switches (at the next frame), the host's for others.
    Returns 'live', 'restart' (the replay says it takes effect only at the next start) or None (no answer)."""
    phone.send(f'env {key}={"" if value is None else value}')
    rx = r'ctl: env ' + re.escape(key) + r'=.* applied' if key.startswith('DM_VK_') else r'DM_CTL: env ' + re.escape(key) + '='
    lines = phone.wait_for(rx, timeout)
    if lines is None:
        return None
    return 'restart' if any(re.search(rx, ln) and 'restart only' in ln for ln in lines) else 'live'


def window(phone, frames, settle, timeout):
    """The frames of one window: settle + frames captured, the settling ones dropped."""
    phone.send(f'capture {settle + frames}')
    lines = phone.wait_for(r'ctl: capture done', timeout)
    if lines is None:
        return None
    caps = parse_captures(lines)
    return caps[settle:]


def screenshot(phone, path, timeout=20):
    phone.send('screenshot')
    lines = phone.wait_for(r'ctl: screenshot of frame|ctl: screenshot:', timeout) or []
    for ln in lines:
        m = re.search(r'screenshot of frame \d+, [0-9x]+ → (\S+)', ln)
        if m:
            phone.pull(m.group(1), path)
            return True
    return False


def run(phone, plan, frames, settle, rounds, shots, out, say=print, switch_timeout=15):
    """Every switch of the plan (with the noise pair first); returns the results and whether every window gave frames."""
    fps_guess = 30
    timeout = 20 + (settle + frames) * 3 / fps_guess   # a slow scene at 10 fps still finishes
    results, ok = [], True
    for name, test, base, what in [('(noise)', None, None, 'nothing changes: the spread between two identical windows')] + plan:
        say(f'{name}: {what}')
        frames_ab = {'A': [], 'B': []}
        for i, side in enumerate(order(rounds)):
            if name != '(noise)':
                value = test if side == 'B' else base
                how = set_switch(phone, name, value, switch_timeout)
                if how is None:
                    say(f'  {name}={value}: no answer in the log (is the switch spelled right?)')
                    ok = False
                    break
                if how == 'restart':
                    say(f'  {name} takes effect only at the next start: an A/B in one run measures nothing (compare two runs instead)')
                    ok = False
                    break
            w = window(phone, frames, settle, timeout)
            if not w:
                say(f'  window {i + 1} ({side}): no frames')
                ok = False
                continue
            frames_ab[side] += w
            say(f'  window {i + 1} ({side}): {len(w)} frames, recording {statistics.median(f["recording"] for f in w):.2f} ms, '
                f'frame {statistics.median(f["ms"] for f in w):.2f} ms')
            if shots and i < 2 and name != '(noise)':
                screenshot(phone, out / f'{name}-{side}.png')
        if name != '(noise)':
            set_switch(phone, name, base, switch_timeout)   # back to the build's default
        cmp = compare(frames_ab['A'], frames_ab['B'])
        results.append({'switch': name, 'test': test, 'base': base, 'what': what, 'compare': cmp, 'frames': frames_ab,
                        'advice': advice(name, test, base, cmp) if name != '(noise)' else ''})
    return results, ok


def report(results, meta):
    """results.md: one row a switch, then what to make default."""
    def cell(m):
        if not m:
            return 'n/a'
        sign = '+' if m['diff'] >= 0 else ''
        return f"{m['a']:.2f} → {m['b']:.2f} ({sign}{m['diff']:.2f}, {m['verdict']})"
    rows = ['| Switch | Tried | Frame ms | Recording ms | GPU ms | Draws A / B | Advice |', '|---|---|---|---|---|---|---|']
    for r in results:
        c = r['compare']
        tried = 'nothing' if r['switch'] == '(noise)' else f"{r['test']} (default {'unset' if r['base'] is None else r['base']})"
        rows.append(f"| {r['switch']} | {tried} | {cell(c.get('ms'))} | {cell(c.get('recording'))} | {cell(c.get('gpu'))} | "
                    f"{c['draws'][0]:.0f} / {c['draws'][1]:.0f} | {r['advice']} |")
    head = [f"# A/B of the replay's speed switches ({meta['when']})", '',
            f"Phone {meta['phone']}, {meta['frames']} frames a window after {meta['settle']} settling, {meta['rounds']} A/B pairs a switch. "
            'Each cell: A (the default) → B (the switch tried), medians, lower is better; "same" when the difference is within the noise or under 2 %. '
            'The (noise) row changed nothing: a difference no larger than its own is not a real one. A game held at its frame rate shows gains in recording and GPU '
            'time (headroom) rather than in frame time.', '']
    todo = [r for r in results if r['advice'].startswith(('turn it on', 'change the default'))]
    tail = ['', '## To make default', ''] + ([f"- {r['switch']}={r['test']}: {r['what']}" for r in todo] or ['- nothing: no switch was clearly faster'])
    return '\n'.join(head + rows + tail) + '\n'


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--preset', default='rp6', choices=sorted(PRESETS))
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--switch', action='append', default=[])
    ap.add_argument('--frames', type=int, default=120)
    ap.add_argument('--settle', type=int, default=30)
    ap.add_argument('--rounds', type=int, default=3)
    ap.add_argument('--shots', action='store_true')
    ap.add_argument('--serial', default=os.environ.get('ANDROID_SERIAL'))
    ap.add_argument('--pkg', default='dev.nxnative.android')
    ap.add_argument('--adb')
    ap.add_argument('--out')
    a = ap.parse_args(argv)
    plan = PRESETS[a.preset]
    if a.switch:
        plan = []
        for s in a.switch:
            m = re.fullmatch(r'(DM_[A-Z0-9_]+)=([^/]*)(?:/(.*))?', s)
            if not m:
                sys.exit(f'error: --switch {s}: KEY=TEST or KEY=TEST/BASE')
            plan.append((m.group(1), m.group(2), m.group(3), 'your switch'))
    if a.list:
        for name, test, base, what in plan:
            print(f"{name}={test} (default {'unset' if base is None else base}): {what}")
        return 0
    if a.frames < 10 or a.rounds < 1 or a.settle < 0:
        sys.exit('error: --frames at least 10, --rounds at least 1')
    phone = Phone(find_adb(a.adb), a.serial, a.pkg)
    phone.start()
    when = datetime.datetime.now().strftime('%Y-%m-%d %H:%M')
    out = Path(a.out) if a.out else Path.cwd() / 'ab-results' / datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    out.mkdir(parents=True, exist_ok=True)
    model = phone.sh('getprop ro.product.model', check=False).strip() or 'unknown'
    print(f'{model}: {len(plan)} switches, about {len(plan) * a.rounds * 2 * (a.frames + a.settle) / 30 / 60 + 1:.0f} minutes at 30 fps. Keep the game in its scene.')
    results, ok = run(phone, plan, a.frames, a.settle, a.rounds, a.shots, out)
    meta = {'when': when, 'phone': model, 'frames': a.frames, 'settle': a.settle, 'rounds': a.rounds}
    (out / 'results.md').write_text(report(results, meta), encoding='utf-8')
    (out / 'results.json').write_text(json.dumps({'meta': meta, 'results': results}, indent=1), encoding='utf-8')
    print(f'\nwritten: {out / "results.md"}')
    for r in results[1:]:
        print(f"  {r['switch']}: {r['advice']}")
    return 0 if ok else 1


if __name__ == '__main__':
    sys.exit(main())
