"""selftest.py -- check the walker against the decks of aasrc/4LAL.

    python selftest.py [PATH_TO_4LAL] [--quick]

PATH_TO_4LAL defaults to ../4LAL (clone github.com/aasrc/4LAL beside this repository). Five checks:
  1. every library testbench (lib/UT_*.cir) walks clean, except the negative controls (UT_W4_*S.cir: the same networks
     without twins), which must report errors;
  2. the symbolic walk equals the walk on every starting word (each word's errors, root flags and drawn symbols), for a
     few testbenches with their lines in flight as variables;
  3. damage: for a few testbenches, each transistor in turn is removed, or its gate moved to the complement rail, and the
     circuit walked again; every damaged circuit must be reported;
  4. 4L.cir's cells walked alone: their equations and requirements against the library's DATASHEET, a damaged buffer,
     and annotate; and cir/4L.cir and cir/2L.cir byte for byte the same as aasrc/4LAL's lib/4L.cir and common/2L.cir
     (an older clone of aasrc/4LAL fails this);
  5. a bounded loss declared with `* LOSS:`: an error undeclared, a warning declared, and the symbolic walk agrees.
--quick walks fewer testbenches in checks 2 and 3. Exit status 1 if any check fails.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import collections
import glob
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bdd                                                             # noqa: E402
import family_2lal as fam                                              # noqa: E402
import spice                                                           # noqa: E402
import symbolic                                                        # noqa: E402
import walk                                                            # noqa: E402


def check_library(root):
    bad = 0
    for path in sorted(glob.glob(os.path.join(root, 'lib', 'UT_*.cir'))):
        d = spice.read(path)
        c = walk.Circuit(d.clocks, d.devices, d.seed, walk.read_hold(path))
        _, _, errors, _ = walk.walk(c, d.periods)
        n = sum(1 for e in errors if e[5] == 'error')
        control = os.path.basename(path).startswith('UT_W4_') and os.path.splitext(path)[0].endswith('S')
        ok = (n > 0) if control else (n == 0)
        bad += not ok
        print(f'  {os.path.basename(path):22s} {n:3d} errors  {"(negative control) " if control else ""}{"ok" if ok else "FAIL"}')
    return bad


def check_symbolic(root, benches, most_words=64):
    bad = 0
    for b in benches:
        path = os.path.join(root, 'lib', b)
        d = spice.read(path)
        groups, ls = fam.variables(d, 'stems')
        names = [g for g, _ in groups]
        if (1 << len(names)) > most_words:
            names = names[:most_words.bit_length() - 1]
            groups = [g for g in groups if g[0] in names]
        m = bdd.Manager()
        seed = fam.seed_partitions(d, m, groups, ls)
        sc = symbolic.SymCircuit(m, {k: [{s: 1} for s in p] for k, p in d.clocks.items()}, d.devices, seed)
        t0 = time.time()
        pic, held, errs = symbolic.walk(sc, d.periods)
        ts = time.time() - t0
        diff = 0
        for k in range(1 << len(names)):
            bits = {n: (k >> j) & 1 for j, n in enumerate(names)}
            s1 = {x: next(v for v, f in p.items() if m.value(f, bits)) for x, p in seed.items()}
            s1 = {x: v for x, v in s1.items() if v is not None}
            c = walk.Circuit(d.clocks, d.devices, s1)
            cpic, cheld, cerr, _ = walk.walk(c, d.periods)
            want = collections.Counter((p, t, kd, tx, bool(r), sv) for p, t, kd, tx, r, sv in cerr)
            got = collections.Counter((p, t, kd, tx, bool(m.value(r, bits)), sv) for p, t, kd, tx, f, r, sv in errs
                                      if m.value(f, bits))
            same = want == got and all(
                ''.join(next(v for v, f in pp.items() if m.value(f, bits)) for pp in pic[x]) == cpic[x] for x in c.nodes)
            diff += not same
        bad += bool(diff)
        print(f'  {b:22s} {len(names)} variables, {1 << len(names)} words: symbolic {ts:.1f} s, {len(errs)} reports; '
              f'{"equal to the walk on every word" if not diff else f"DIFFERS on {diff} words"}')
    return bad


def check_damage(root, benches):
    """every removed transistor and every gate moved to the other rail must be reported; returns the benches where one was not"""
    missed = 0
    for b in benches:
        path = os.path.join(root, 'lib', b)
        d = spice.read(path)
        comp = {}
        nets = {n for dv in d.devices for n in dv[2:]}
        for x in sorted(nets):
            if x.endswith('t') and (x[:-1] + 'c' in d.clocks or x[:-1] + 'c' in nets):
                comp[x], comp[x[:-1] + 'c'] = x[:-1] + 'c', x
        caught = collections.Counter()
        t0 = time.time()
        for i, (nm, k, g, a, e) in enumerate(d.devices):
            for how in ('rm', 'sw'):
                if how == 'sw' and g not in comp:
                    continue
                devs = d.devices[:i] + d.devices[i + 1:] if how == 'rm' else \
                    d.devices[:i] + [(nm, k, comp[g], a, e)] + d.devices[i + 1:]
                c = walk.Circuit(d.clocks, devs, d.seed, walk.read_hold(path))
                _, _, errors, _ = walk.walk(c, d.periods)
                caught[(how, any(e5 == 'error' for *_, e5 in errors))] += 1
        for how, what in (('rm', 'removed'), ('sw', 'gate on the other rail')):
            y, n = caught[(how, True)], caught[(how, False)]
            print(f'  {b:22s} {what:22s} {y} of {y + n} reported{"" if not n else f"   NOT REPORTED: {n}"}')
        missed += bool(caught[('rm', False)] or caught[('sw', False)])
        print(f'  {"":22s} ({time.time() - t0:.0f} s)')
    return missed


# the DATASHEET of 4L.cir: each cell's outputs, and requirements, as functions of its inputs (written with & | ^ !)
DATASHEET = {
    'l4_buf': ({'ao': 'ai'}, {}),
    'l4_not': ({'ao': '!ai'}, {}),
    'l4_cnot': ({'co': 'ci', 'to': 'ti ^ ci'}, {}),
    'l4_andc': ({'ao': 'ai', 'bo': 'bi', 'yo': 'ai & bi'}, {}),
    'l4_andu': ({'ao': 'ai', 'bo': 'bi'}, {'yi': 'ai & bi'}),
    'l4_orc': ({'ao': 'ai', 'bo': 'bi', 'yo': 'ai | bi'}, {}),
    'l4_oru': ({'ao': 'ai', 'bo': 'bi'}, {'yi': 'ai | bi'}),
    'l4_ha': ({'ao': 'ai', 'so': 'ai ^ bi', 'co': 'ai & bi'}, {}),
    'l4_hau': ({'ao': 'ai', 'bo': 'ai ^ si'}, {'ci': 'ai & !si'}),
    'l4_peres1': ({'ao': 'ai', 'bo': 'ai ^ bi', 'co': 'ci ^ ai & bi'}, {}),
    'l4_or3c': ({'ao': 'ai', 'bo': 'bi', 'co': 'ci', 'yo': 'ai | bi | ci'}, {}),
    'l4_or3u': ({'ao': 'ai', 'bo': 'bi', 'co': 'ci'}, {'yi': 'ai | bi | ci'}),
    'l4_fred1': ({'co': 'ci', 'xo': '!ci & xi | ci & yi', 'yo': '!ci & yi | ci & xi'}, {}),
    'l4_andg': ({'ac': 'ar', "br'": 'br', 'yo': 'ar & br'}, {}),             # declared in cir/4L_conventions.txt
    'l4_andgu': ({'ar': 'ac', "br'": 'br'}, {'yi': 'ac & br'}),
}
SERIES = ('l4_andz', 'l4_andzu')        # a series AND with its middle node left internal (not carried and decomputed):
                                        # the node strands charge, so the walk must object


def _fn(m, text):
    """a function from a small expression: names, ! & ^ | and parentheses, in Verilog's order of precedence"""
    toks = re.findall(r'[A-Za-z_]\w*|[!&^|()]', text)
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def take():
        pos[0] += 1
        return toks[pos[0] - 1]

    def atom():
        t = take()
        if t == '!':
            return m.not_(atom())
        if t == '(':
            f = level(0)
            take()
            return f
        return m.var(t)
    ops = [('|', m.or_), ('^', m.xor), ('&', m.and_)]

    def level(k):
        if k == len(ops):
            return atom()
        f = level(k + 1)
        while peek() == ops[k][0]:
            take()
            f = ops[k][1](f, level(k + 1))
        return f
    return level(0)


def m_const(m, g):
    return g in (0, 1)


def check_cells(root):
    """4L.cir's cells walked alone: equations and requirements against the DATASHEET; a damaged buffer; annotate"""
    import annotate
    import family_2lal
    import ip
    import logic
    lib, two = os.path.join(root, 'lib', '4L.cir'), os.path.join(root, 'common', '2L.cir')
    top, subs, own = spice.library(lib, with_files=[two])
    conv = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cir', '4L_conventions.txt')
    decl = family_2lal.decls(annotate.read_text(conv).splitlines())
    bad = 0
    for n in own:
        r = ip.walk_cell(spice.read_subckt(top, subs, n), family_2lal, decl.get(n, {}))
        if n in SERIES:
            objected = bool(r.interfere or r.everywhere or any(x and m_const(r.m, g) for x, g in r.requires))
            bad += not objected
            print(f'  {n:12s} {"reported" if objected else "NOT REPORTED"} (series AND: stranded charge)')
            continue
        if n not in DATASHEET:
            print(f'  {n:12s} {"not walked" if r.skip else "walked"} (not in the table)')
            continue
        want, req = DATASHEET[n]
        m, care = r.m, r.care
        got = dict(r.equations)
        ok = not r.skip and r.stateless and not r.problems and set(got) == set(want)
        ok = ok and all(m.and_(m.xor(got[o], _fn(m, e)), care) == 0 for o, e in want.items())
        need = {x: g for x, g in r.requires if x}
        ok = ok and set(need) == set(req) and all(m.and_(m.xor(need[x], _fn(m, e)), care) == 0 for x, e in req.items())
        ok = ok and not [g for x, g in r.requires if x is None]
        bad += not ok
        print(f'  {n:12s} {"ok" if ok else "WRONG"}   ' + '   '.join(f'{o} = {logic.text(m, f, care=care)}' for o, f in r.equations)
              + ''.join(f'   (requires {x} = {logic.text(m, g, care=care)})' for x, g in r.requires if x))
    full = ip.walk_cell(spice.read_subckt(top, subs, 'l4_peres1'), family_2lal, {})
    one = ip.walk_cell(spice.read_subckt(top, subs, 'l4_peres1'), family_2lal, {}, words=1)
    same = [logic.text(full.m, f, care=full.care) for _, f in full.equations] ==         [logic.text(one.m, f, care=one.care) for _, f in one.equations]
    bad += not same
    print(f'  L4_PERES1 with one word of variables: the same equations ({one.m.size()} BDD nodes, not {full.m.size()}): '
          f'{"yes" if same else "NO"}')
    cell = spice.read_subckt(top, subs, 'l4_buf')
    cell.devices = [d for d in cell.devices if not d[0].startswith('x0.x1.')]
    r = ip.walk_cell(cell, family_2lal, {})
    caught = any('input not returned to rest' in e for e in r.errors)
    bad += not caught
    print(f'  L4_BUF without the t-gate that returns ai to rest: {"reported" if caught else "NOT REPORTED"}')
    text = annotate.read_text(lib)
    once = annotate.write(text, {'L4_ANDC': ['* walker >>> x', '* a', '* walker <<<']})
    twice = annotate.write(once, {'L4_ANDC': ['* walker >>> x', '* a', '* walker <<<']})
    same = once == twice and annotate.strip(once) == text and '\r\n' in once
    bad += not same
    print(f'  annotate: a second run changes nothing, and removing the blocks gives back 4L.cir: {"yes" if same else "NO"}')
    return bad


def check_copies(root):
    """cir/4L.cir and cir/2L.cir are copies of aasrc/4LAL's lib/4L.cir and common/2L.cir"""
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cir')
    bad = 0
    for mine, theirs in (('4L.cir', os.path.join('lib', '4L.cir')), ('2L.cir', os.path.join('common', '2L.cir'))):
        same = open(os.path.join(here, mine), 'rb').read() == open(os.path.join(root, theirs), 'rb').read()
        bad += not same
        print(f'  cir/{mine} {"is" if same else "is NOT"} a copy of aasrc/4LAL {theirs.replace(os.sep, "/")}')
    return bad


def check_loss():
    """A bounded loss declared with `* LOSS:`: a node charged through a t-gate that opens while its clock is high, so the
    charge stays when the clock falls and is lost when the t-gate opens again (a jump, every period). Undeclared it is an
    error; declared, a warning; and the symbolic walk agrees."""
    bs = chr(92)
    clocks = {'c': '/^' + bs + 'v', 'a': '^' + bs + 'v/', 'ab': 'v/^' + bs}
    devs = [('n1', 'n', 'a', 'c', 'm'), ('p1', 'p', 'ab', 'c', 'm')]
    got = []
    for loss in (None, ['^m$']):
        _, _, errs, _ = walk.walk(walk.Circuit(clocks, devs, {'m': 0}, loss=loss), 3)
        m = bdd.Manager()
        sc = symbolic.SymCircuit(m, {k: [{s: 1} for s in w] for k, w in clocks.items()}, devs, {'m': {0: 1}}, loss=loss)
        _, _, serrs = symbolic.walk(sc, 3)
        got.append(([(e[2], e[5]) for e in errs], [(e[2], e[6]) for e in serrs]))
    ok = got == [([('jump', 'error')], [('jump', 'error')]), ([('jump', 'warning')], [('jump', 'warning')])]
    print(f'  charge left on a node and lost later: an error, and a warning once declared LOSS: {"yes" if ok else "NO " + str(got)}')
    return not ok


def main():
    if any(a in ('-h', '--help') for a in sys.argv[1:]):
        print(__doc__.strip())
        return
    unknown = [a for a in sys.argv[1:] if a.startswith('-') and a != '--quick']
    if unknown:
        sys.exit(f'selftest: unknown option {unknown[0]} (python selftest.py [PATH_TO_4LAL] [--quick])')
    args = [a for a in sys.argv[1:] if not a.startswith('-')]
    root = args[0] if args else os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', '4LAL')
    if not os.path.isdir(os.path.join(root, 'lib')):
        sys.exit(f'{root}: no lib/ folder; give the path to a clone of aasrc/4LAL')
    quick = '--quick' in sys.argv
    print('1. the library testbenches')
    bad = check_library(root)
    print('2. the symbolic walk against the walk, word by word')
    bad += check_symbolic(root, ['UT_4L_CNOT.cir', 'UT_4L_AND.cir'] if quick else
                          ['UT_4L_CNOT.cir', 'UT_4L_AND.cir', 'UT_4L_HA.cir', 'UT_4L_PERES.cir', 'UT_W4_AND4S.cir'])
    print('3. damaged circuits')
    bad += check_damage(root, ['UT_4L_CNOT.cir'] if quick else ['UT_4L_CNOT.cir', 'UT_4L_HA.cir', 'UT_W4_AO22.cir'])
    print('4. the cells of 4L.cir walked alone')
    bad += check_cells(root)
    bad += check_copies(root)
    print('5. a declared bounded loss')
    bad += check_loss()
    print('selftest:', 'ok' if not bad else f'{bad} FAILED')
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
