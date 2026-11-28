"""check_rewrite.py on modules patch_nso.py really rewrote (synthetic NROs, no game files), with defects put into the output as a broken rewriter would leave them."""
import contextlib
import io
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(TOOLS), str(TOOLS / 'tests')]
import check_rewrite  # noqa: E402
from test_nso_match import image  # noqa: E402

RET = 0xD65F03C0
ADD_X18 = 0x91000652        # add x18, x18, #1
MRS_X18_CNTPCT = 0xD53BE032
MRS_X0_CNTPCT = 0xD53BE020
MRS_X0_TPIDRRO = 0xD53BD060
MRS_X0_TPIDR = 0xD53BD040
MSR_TPIDR_X0 = 0xD51BD040
CSEL_X0_X1_X18 = 0x9A920020  # csel x0, x1, x18, eq
SVC_1 = 0xD4000021
FUNC = 0x100


def nro(functions):
    """A one-segment-per-page NRO around test_nso_match.image's functions (as test_exclusive_windows.rewrite builds it)"""
    raw = image(functions)
    raw[0x1100:0x111c] = raw[0x20:0x3c]
    struct.pack_into('<I', raw, 4, 0x1100)
    struct.pack_into('<ii', raw, 0x1110, 0x3000 - 0x1100, 0x300c + 8 * len(functions) - 0x1100)
    raw[0x10:0x14] = b'NRO0'
    struct.pack_into('<I', raw, 0x18, len(raw))
    struct.pack_into('<6I', raw, 0x20, 0, 0x1000, 0x1000, 0x2000, 0x3000, 0x1000)
    struct.pack_into('<I', raw, 0x38, 0)
    return raw


class Helpers(unittest.TestCase):
    """Rewrite a synthetic module, put a word into the output (no tests of its own: the classes below run them)"""
    def rewrite(self, words, target='android'):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        src = Path(tmp.name) / 'input.nro'
        src.write_bytes(nro({FUNC: words}))
        run = subprocess.run([sys.executable, str(TOOLS / 'patch_nso.py'), str(src), tmp.name, 'nro0', '--target', target],
                             env=os.environ | {'DM_GAME': '', 'DM_REWRITE_J': '1'}, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        return Path(tmp.name)

    def poke(self, out, where, word):
        """Overwrite one word of patched.bin: text at an image offset, or the first word of the patch area"""
        blob = bytearray((out / 'nro0.patched.bin').read_bytes())
        h = check_rewrite.read_header(out / 'nro0.fixups.tsv')
        off = where if where != 'patch' else int(h['PATCH_OFF'], 16)
        struct.pack_into('<I', blob, off, word)
        (out / 'nro0.patched.bin').write_bytes(bytes(blob))

    def whats(self, report, severity):
        return [f.what for f in report.findings if f.severity == severity]


class Rewritten(Helpers):
    def test_clean_rewrite_has_no_errors(self):
        out = self.rewrite([ADD_X18, MRS_X0_CNTPCT, MRS_X0_TPIDRRO, MRS_X0_TPIDR, CSEL_X0_X1_X18, SVC_1, RET])
        r = check_rewrite.check(str(out), 'nro0')
        self.assertEqual(r.target, 'android')
        self.assertEqual(r.errors, [], '\n'.join(map(str, r.findings)))
        self.assertEqual(r.warnings, [])
        self.assertGreater(r.patch_bytes, 0)

    def test_x18_counter_gate_is_clean(self):   # the host writes the counter to the K18 slot (hle.c gate_dispatch)
        out = self.rewrite([MRS_X18_CNTPCT, RET])
        r = check_rewrite.check(str(out), 'nro0')
        self.assertEqual(r.errors, [], '\n'.join(map(str, r.findings)))
        self.assertEqual(r.warnings, [])

    def test_stub_reading_tpidrro_is_an_error(self):   # the v0.3.44 crash: a stub that reads tpidrro_el0 on Linux
        out = self.rewrite([CSEL_X0_X1_X18, RET])
        self.poke(out, 'patch', MRS_X0_TPIDRRO)
        r = check_rewrite.check(str(out), 'nro0')
        self.assertEqual(len(r.errors), 1, '\n'.join(map(str, r.findings)))
        self.assertEqual(r.errors[0].where, 'patch')
        self.assertIn('tpidrro_el0', r.errors[0].what)

    def test_stub_writing_tpidr_or_naming_x18_is_an_error(self):
        for word, text in ((MSR_TPIDR_X0, 'thread pointer'), (ADD_X18, 'x18')):
            with self.subTest(text=text):
                out = self.rewrite([CSEL_X0_X1_X18, RET])
                self.poke(out, 'patch', word)
                self.assertTrue(any(text in w for w in self.whats(check_rewrite.check(str(out), 'nro0'), 'error')))

    def test_missed_text_sites_are_errors(self):
        for word, text in ((ADD_X18, 'names x18'), (MRS_X0_TPIDRRO, 'thread register'), (MRS_X0_CNTPCT, 'counter'), (SVC_1, 'svc')):
            with self.subTest(text=text):
                out = self.rewrite([0xD503201F, RET])   # nop; ret
                self.poke(out, FUNC, word)
                r = check_rewrite.check(str(out), 'nro0')
                self.assertEqual([(f.where, f.offset) for f in r.errors], [('text', FUNC)], '\n'.join(map(str, r.findings)))
                self.assertIn(text, r.errors[0].what)

    def test_apple_stubs_may_read_tpidrro(self):   # on Apple tpidrro_el0 is the TSD base the stubs are meant to read
        out = self.rewrite([ADD_X18, CSEL_X0_X1_X18, RET], target='apple')
        r = check_rewrite.check(str(out), 'nro0')
        self.assertEqual(r.target, 'apple')
        self.assertEqual(r.errors, [], '\n'.join(map(str, r.findings)))

    def test_command_line_exit_codes(self):
        out = self.rewrite([MRS_X18_CNTPCT, RET])
        run = lambda *a: subprocess.run([sys.executable, str(TOOLS / 'check_rewrite.py'), str(out), 'nro0', *a], capture_output=True, text=True)  # noqa: E731
        self.assertEqual(run().returncode, 0)
        self.assertEqual(run('--strict').returncode, 0)   # clean: no warning for --strict to fail on
        warned = check_rewrite.Report('nro0', 'android', [check_rewrite.Finding('warning', 'text', 0, 'no MOD0')], 0, 0, 0)
        with unittest.mock.patch.object(check_rewrite, 'check', return_value=warned), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check_rewrite.main([str(out), 'nro0']), 0)
            self.assertEqual(check_rewrite.main([str(out), 'nro0', '--strict']), 1)   # --strict fails on a warning too
        self.poke(out, 'patch', MRS_X0_TPIDRRO)
        r = run()
        self.assertEqual(r.returncode, 1)
        self.assertIn('[RED] error: patch', r.stdout)


class PackStep(Helpers):
    """pack_android.py's rewrite_check on a staging folder, as the rewrite step runs it before swap_in"""
    def staged(self):
        out = self.rewrite([CSEL_X0_X1_X18, RET])
        sys.path.insert(0, str(TOOLS.parents[1] / 'scripts'))
        import pack_android  # pyright: ignore[reportMissingImports]  (scripts/ is put on sys.path just above)
        st = pack_android.staging(out, 'nro0'); st.mkdir()
        for f in out.glob('nro0.*'): f.rename(st / f.name)
        return pack_android, out

    def run_check(self, mode):
        pack_android, out = self.staged()
        self.poke(pack_android.staging(out, 'nro0'), 'patch', MRS_X0_TPIDRRO)
        old = os.environ.get('DM_REWRITE_CHECK')
        os.environ['DM_REWRITE_CHECK'] = mode
        try: pack_android.rewrite_check(out, 'nro0')
        finally:
            if old is None: os.environ.pop('DM_REWRITE_CHECK')
            else: os.environ['DM_REWRITE_CHECK'] = old
        return out

    def test_warn_logs_and_goes_on(self):
        out = self.run_check('warn')
        log = (out / 'rewrite_nro0.log').read_text(encoding='utf-8')
        self.assertIn('[RED] rewrite check error: patch', log)
        self.assertIn('1 error(s)', log)

    def test_strict_stops_the_pack(self):
        pack_android, _ = self.staged()
        with self.assertRaises(pack_android.Error) as e: self.run_check('strict')
        self.assertIn('tpidrro_el0', str(e.exception))

    def test_off_skips(self):
        out = self.run_check('off')
        self.assertFalse((out / 'rewrite_nro0.log').exists())


class Layout(unittest.TestCase):
    def test_far_layout_regions(self):   # patch area before the base, with a back area (patch_nso.py FAR, TWO)
        h = {'TEXT_END': '0x8000', 'PATCH_OFF': '-0x2000000', 'FILE_IMAGE_LEN': '0x10000', 'BACK_OFF': '0x20000', 'BACK_LEN': '0x4000'}
        self.assertEqual(check_rewrite.layout(h, 0x10000 + 0x8000 + 0x4000),
                         [('text', 0, 0x8000, 0), ('patch', 0x10000, 0x8000, -0x2000000), ('back', 0x18000, 0x4000, 0x20000)])

    def test_short_file_is_refused(self):
        with self.assertRaises(ValueError):
            check_rewrite.layout({'TEXT_END': '0x1000', 'PATCH_OFF': '0x10000'}, 0x8000)

    def test_undecodable_words_are_counted(self):
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
        data = struct.pack('<4I', RET, 0xFFFFFFFF, 0xFFFFFFFF, RET)
        ins, undecoded = check_rewrite.scan(data, 0x1000, md)
        self.assertEqual([a for a, *_ in ins], [0x1000, 0x100c])
        self.assertEqual(undecoded, 2)


if __name__ == '__main__':
    unittest.main()
