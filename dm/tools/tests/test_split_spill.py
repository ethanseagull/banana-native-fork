"""shader_split's pool workers send large results back through a temporary file (scan_batch_spilled / unspill), not the pipe: on Windows one pipe write of a
very large result fails with WinError 87 and the split stopped (issue #202, Pokemon Pokopia at 44/48). No game files needed."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'dm/gfx/tools'))
_had = os.environ.get('DM_GAME'); os.environ['DM_GAME'] = '01007BB017812000'   # shader_split loads a profile at import; other tests expect no default game
import shader_split as ss
if _had is None: del os.environ['DM_GAME']
else: os.environ['DM_GAME'] = _had


def fake_scan(job):   # stands in for scan_file: a result that names its job, with a set (ResultUnpickler must build it)
    return job[1], {job[1]: ('w', 'vs', b'c' * 1000, b'k')}, {('a', 'b')}, {}


class Spill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(); self.addCleanup(lambda: __import__('shutil').rmtree(self.tmp))
        self.jobs = [(f'/rom/f{i}', f'f{i}') for i in range(5)]

    def roundtrip(self, spill):
        with mock.patch.object(ss, 'scan_file', side_effect=fake_scan), mock.patch.object(ss, 'SPILL', spill), \
             mock.patch.object(tempfile, 'tempdir', self.tmp):
            v = ss.scan_batch_spilled(self.jobs)
            return v, ss.unspill(v)

    def test_small_result_in_memory(self):
        v, r = self.roundtrip(1 << 30)
        self.assertEqual(v[0], 'b')
        self.assertEqual(r, [fake_scan(j) for j in self.jobs])

    def test_large_result_through_a_file_deleted_after(self):
        v, r = self.roundtrip(0)
        self.assertEqual(v[0], 'f')
        self.assertEqual(r, [fake_scan(j) for j in self.jobs])
        self.assertFalse(os.path.exists(v[1]))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_pool_uses_the_file_path(self):   # real worker processes; DM_SPLIT_SPILL=0 makes every result go through a file
        jobs = [(str(REPO / 'README.md'), 'README.md')]
        with mock.patch.dict(os.environ, {'DM_SPLIT_SPILL': '0', 'DM_GAME': '01007BB017812000'}), mock.patch.object(ss, 'SPILL', 0), contextlib.redirect_stdout(io.StringIO()):
            with ss.pool(1, None, {}, {}) as ex: want = ss.pooled(ex, jobs, 1)
            with ss.pool(2, None, {}, {}) as ex: got = ss.pooled(ex, jobs, 1)
        self.assertEqual(got, want)

    def test_initargs_through_a_file(self):   # the initializer's arguments (the borrowed type trees) through a file where workers are not forked, removed after the pool (issue #482)
        import multiprocessing
        if multiprocessing.get_start_method() == 'fork': self.skipTest('workers are forked here: their arguments are not pickled')
        jobs = [(str(REPO / 'README.md'), 'README.md')]
        trees = {('t', i): b'x' * 64 for i in range(64)}
        # (the system's temporary folder: multiprocessing keeps the forkserver's socket there, so a folder of this test's would be removed under a later pool)
        with mock.patch.dict(os.environ, {'DM_GAME': '01007BB017812000'}), mock.patch.object(ss, 'SPILL', 0), contextlib.redirect_stdout(io.StringIO()):
            with ss.pool(1, None, trees, {}) as ex: want = ss.pooled(ex, jobs, 1)
            p = ss.pool(2, None, trees, {})
            assert isinstance(p, ss.SpilledPool)   # (assert, not assertIsInstance: the type checker narrows p by it)
            self.assertTrue(os.path.isfile(p.path))
            with p as ex: got = ss.pooled(ex, jobs, 1)
        self.assertEqual(got, want)
        self.assertFalse(os.path.exists(p.path))

    def test_init_file_sets_the_globals(self):   # what each worker runs: the arguments read back from the file
        path = os.path.join(self.tmp, 'init.pkl')
        with open(path, 'wb') as f: __import__('pickle').dump(({'c': 1}, {('t', 1): b'tree'}, {7: b'dict'}), f)
        saved = (ss.COMMON, ss.TREES, ss.ZDICTS, ss.LARGE_LOCK)
        try:
            ss._pool_init_file(path, None)
            self.assertEqual((ss.COMMON, ss.TREES, ss.ZDICTS), ({'c': 1}, {('t', 1): b'tree'}, {7: b'dict'}))
        finally:
            ss.COMMON, ss.TREES, ss.ZDICTS, ss.LARGE_LOCK = saved


if __name__ == '__main__':
    unittest.main()
