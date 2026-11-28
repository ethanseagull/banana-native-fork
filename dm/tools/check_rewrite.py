#!/usr/bin/env python3
"""Checks a module that patch_nso.py rewrote: no instruction the host cannot run is left in its code, and no stub reads a register Linux does not set.
Usage: check_rewrite.py <output dir> <module name> [--strict]   (the folder and name given to patch_nso.py; exit 1 when an error is found, with --strict also on a warning)

Why: v0.3.44 shipped a rewrite whose CSEL stubs read tpidrro_el0, which Linux keeps at 0 for arm64 tasks, and every game crashed at boot (#481). The rewriter's own tests
emulate single stubs; nothing looked at the whole output. This reads <name>.patched.bin back as the loader lays it out (loader.c map_image) and disassembles:
  · the text's code ranges (nso_code.data_blocks left out, as patch_nso.py leaves them alone) and every patch area (front, back);
  · <name>.gates.tsv.
Errors (the code crashes or corrupts state when it runs):
  · text: an instruction naming x18/w18, mrs/msr tpidr_el0 or tpidrro_el0, svc, or a cntpct_el0/cntvct_el0 read: a site the rewriter missed;
  · patch area, --target android: mrs tpidrro_el0 (0 on Linux); msr tpidr_el0 (Bionic's thread pointer); an instruction naming x18/w18 (the platform register);
  · patch area, either target: svc.
Warnings (wrong but not fatal, or not proven):
  · gates.tsv: a cntpct/cntvct gate whose register is x18. The host writes regs[18], but _dm_gate never reloads x18 and nothing writes the K18 slot (hle.c gate_dispatch,
    entry.S), so the guest's x18 keeps its old value;
  · the text's data blocks could not be found (no MOD0 or unwind table): the whole text was checked as code.
Info: words in the code ranges that Capstone does not decode (padding, literal pools). They are counted, not judged.
pack_android.py runs this after each rewrite (rewrite_check). It logs findings and fails the pack on an error only when DM_REWRITE_CHECK=strict."""
import os
import re
import struct
import sys
from typing import NamedTuple

import capstone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import nso_code  # noqa: E402

R18 = re.compile(r'\b[xw]18\b')
# (mask, value, name) of the system instructions checked, matched on the word as patch_nso.py's scan matches them
MRS_TPIDR, MSR_TPIDR, MRS_TPIDRRO, MSR_TPIDRRO = 0xD53BD040, 0xD51BD040, 0xD53BD060, 0xD51BD060
MRS_CNTPCT, MRS_CNTVCT = 0xD53BE020, 0xD53BE040
SVC_MASK, SVC = 0xFFE0001F, 0xD4000001


class Finding(NamedTuple):
    severity: str   # 'error' or 'warning'
    where: str      # 'text', 'patch', 'back' or 'gates'
    offset: int     # in the module image (a front patch area's offsets are negative, as PATCH_OFF)
    what: str

    def __str__(self):
        sign = '-' if self.offset < 0 else ''
        return f'{self.severity}: {self.where} {sign}{abs(self.offset):#x}: {self.what}'


class Report(NamedTuple):
    module: str
    target: str
    findings: list
    undecoded: int   # words in the text's code ranges Capstone does not decode
    code_bytes: int  # bytes of text checked as code
    patch_bytes: int

    @property
    def errors(self): return [f for f in self.findings if f.severity == 'error']

    @property
    def warnings(self): return [f for f in self.findings if f.severity == 'warning']


def read_header(path):
    """fixups.tsv's '# KEY\\tVALUE' header lines → {KEY: str}"""
    out = {}
    with open(path, encoding='utf-8') as f:
        for line in f:
            if not line.startswith('# '): continue
            k, _, v = line[2:].rstrip('\n').partition('\t')
            out[k] = v
    return out


def layout(header, size):
    """The code regions of the file: [(where, file offset, length, image offset)], as loader.c map_image places them"""
    i = lambda k, d=0: int(header[k], 16) if k in header else d   # noqa: E731
    text_end, patch_off = i('TEXT_END'), i('PATCH_OFF')
    regions = [('text', 0, text_end, 0)]
    if patch_off < 0:   # patch area before the base (patch_nso.py FAR): file = image part, front patch area, back patch area (TWO)
        fl, bl = i('FILE_IMAGE_LEN'), i('BACK_LEN')
        if size < fl + bl: raise ValueError(f'patched.bin is {size:#x} bytes, shorter than FILE_IMAGE_LEN {fl:#x} + BACK_LEN {bl:#x}')
        regions.append(('patch', fl, size - bl - fl, patch_off))
        if bl: regions.append(('back', size - bl, bl, i('BACK_OFF')))
    else:
        if size < patch_off: raise ValueError(f'patched.bin is {size:#x} bytes, shorter than PATCH_OFF {patch_off:#x}')
        regions.append(('patch', patch_off, size - patch_off, patch_off))
    return regions


def code_ranges(img, text_end, md, findings):
    """The text's code ranges, without its data blocks (patch_nso.py CODE_RANGES)"""
    try:
        blocks = nso_code.data_blocks(img, text_end, md)
    except Exception as e:   # no MOD0 or unwind table: check it all, and say so
        findings.append(Finding('warning', 'text', 0, f'data blocks not found ({type(e).__name__}: {e}); the whole text is checked as code'))
        return [(0, text_end)]
    return list(zip([0] + [e for _, e in blocks], [s for s, _ in blocks] + [text_end]))


def scan(data, base, md):
    """(address, word, mnemonic, operands) of each word Capstone decodes in data at base, and the number it does not (as patch_nso.py x18_words, going on after such a word)"""
    out, undecoded, a, end = [], 0, 0, len(data) & ~3
    while a < end:
        stop = min(end, a + 0x4000); last = a - 4
        for addr, _, mn, op in md.disasm_lite(data[a:stop], base + a):
            last = addr - base
            out.append((addr, struct.unpack_from('<I', data, last)[0], mn, op))
        if last + 4 >= stop: a = stop
        else: undecoded += 1; a = last + 8   # the word after the last decoded one is no instruction
    return out, undecoded


def judge(where, android, ins, findings):
    for addr, w, mn, op in ins:
        m = w & 0xFFFFFFE0
        if where == 'text':
            if R18.search(op): what = f'{mn} {op}: names x18, not rewritten'
            elif m in (MRS_TPIDR, MSR_TPIDR, MRS_TPIDRRO, MSR_TPIDRRO): what = f'{mn} {op}: thread register access, not rewritten'
            elif m in (MRS_CNTPCT, MRS_CNTVCT): what = f'{mn} {op}: counter read, not rewritten'
            elif w & SVC_MASK == SVC: what = f'{mn} {op}: svc, not rewritten'
            else: continue
        else:
            if w & SVC_MASK == SVC: what = f'{mn} {op}: svc in a stub'
            elif android and m == MRS_TPIDRRO: what = f'{mn} {op}: reads tpidrro_el0, which Linux keeps at 0 (the v0.3.44 crash, #481)'
            elif android and m in (MSR_TPIDR, MSR_TPIDRRO): what = f'{mn} {op}: writes the thread pointer Bionic owns'
            elif android and R18.search(op): what = f'{mn} {op}: names x18, the platform register'
            else: continue
        findings.append(Finding('error', where, addr, what))


def check(out_dir, name):
    """Report for <out_dir>/<name>.* as patch_nso.py wrote them"""
    p = lambda ext: os.path.join(out_dir, f'{name}.{ext}')   # noqa: E731
    header = read_header(p('fixups.tsv'))
    with open(p('patched.bin'), 'rb') as f: blob = f.read()
    android = header.get('TARGET_ANDROID') == '1'
    md = capstone.Cs(capstone.CS_ARCH_ARM64, capstone.CS_MODE_ARM)
    findings, undecoded, code_bytes, patch_bytes = [], 0, 0, 0
    for where, fo, n, io in layout(header, len(blob)):
        if where == 'text':
            for lo, hi in code_ranges(blob, n, md, findings):
                ins, u = scan(blob[lo:hi], lo, md)
                judge('text', android, ins, findings); undecoded += u; code_bytes += hi - lo
        else:
            ins, _ = scan(blob[fo:fo + n], io, md)
            judge(where, android, ins, findings); patch_bytes += n
    gates = p('gates.tsv')
    if os.path.exists(gates):
        with open(gates, encoding='utf-8') as f:
            for line in f:
                cols = line.rstrip('\n').split('\t')
                if len(cols) >= 4 and cols[1] in ('cntpct', 'cntvct') and cols[2] == '18':
                    findings.append(Finding('warning', 'gates', int(cols[3], 16),
                                            f'mrs x18, {cols[1]}_el0 through the host gate: the host does not write the guest\'s x18 slot (K18), so x18 keeps its old value'))
    findings.sort(key=lambda f: (f.severity != 'error', f.where, f.offset))
    return Report(name, 'android' if android else 'apple', findings, undecoded, code_bytes, patch_bytes)


def summary(r):
    return (f'{r.module} ({r.target}): {len(r.errors)} error(s), {len(r.warnings)} warning(s); {r.code_bytes:#x} bytes of code and {r.patch_bytes:#x} of patch area checked, '
            f'{r.undecoded} undecoded word(s) in the code ranges')


def main(argv):
    args = [a for a in argv if a != '--strict']
    if len(args) != 2: sys.exit('usage: check_rewrite.py <output dir> <module name> [--strict]')
    r = check(*args)
    for f in r.findings[:200]: print(('[RED] ' if f.severity == 'error' else '') + str(f))
    if len(r.findings) > 200: print(f'... {len(r.findings) - 200} more')
    print(summary(r))
    return 1 if r.errors or ('--strict' in argv and r.warnings) else 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
