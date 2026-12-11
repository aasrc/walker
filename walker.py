"""walker.py -- check an adiabatic circuit in an ngspice deck, and extract its logic, without simulating it.

    python walker.py check DECK [-D NAME=VALUE ...] [--family 2lal] [--periods N] [--all]
    python walker.py equations DECK [-D ...] [--free auto | --free NAME=LINE[,LINE...] ...] [--lines REGEX] [--errors]
                                    [--inputs [NAME=]LINE,... --outputs [NAME=]LINE,...] [--verilog FILE] [--periods N]
    python walker.py annotate LIBRARY [--equations] [--verilog] [--out FILE] [--cells REGEX] [--conventions FILE]

check       walks the circuit from the deck's starting values (.ic), tick by tick, transistor by transistor, and reports
            what breaks the adiabatic rules: conflicts, jumps, switching under current, charge sharing, stranded charge,
            weak drive, floating clamped nodes. Each report is a root or a follow-on of an earlier one (shown with --all).
            Exit status 1 if there is an error.
equations   walks it once for every starting word at the same time, with the starting values of the lines in flight as
            variables (--free auto: every line that carries data at the start, each stage its own; or name the lines).
            It writes the starting words in which the walk is clean as relations (a3 = a2, y2 = a2&b2, ...), then each
            line's value at each of its pulses as an equation of the independent variables (--errors lists the errors,
            each with the words in which it occurs). --verilog writes the values at each line's last pulse as a Verilog
            module. With --inputs and --outputs, it writes a cell's outputs as functions of its inputs instead; an output
            the inputs do not determine (an input left out, say) is reported, no module is written, and the exit
            status is 1.
annotate    walks each subcircuit of a library alone, as IP (ip.py), and writes a copy of the library with its equations
            and/or Verilog in comments above each .SUBCKT line (annotate.py); nothing else in the copy changes.

The family module (family_<name>.py beside this file) says what a line is and how variables enter. This release has the
2LAL family module (dual-rail 2LAL and 4LAL, quad-rail 2LAL).

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import argparse
import collections
import hashlib
import importlib
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import bdd                                                             # noqa: E402
import logic                                                           # noqa: E402
import spice                                                           # noqa: E402
import symbolic                                                        # noqa: E402
import walk                                                            # noqa: E402


def load(args):
    defs = {}
    for d in args.define or ():
        k, _, v = d.partition('=')
        defs[k.strip()] = v.strip()
    t0 = time.time()
    deck = spice.read(args.deck, defs, include=args.include or ())
    fam = importlib.import_module('family_' + args.family)
    periods = args.periods or deck.periods
    used = {n for d in deck.devices for n in d[2:]}
    bad = spice.nonperiodic(deck, periods, used)
    if bad:
        name, node, k = bad[0]
        raise ValueError(f'source {name} ({node}) changes from period to period: period {deck.sample + k} differs from '
                         f'period {deck.sample}, which walker samples and repeats for all {periods} periods walked'
                         + (f' (and {len(bad) - 1} more sources)' if len(bad) > 1 else ''))
    reset, by = spice.reset_seed(deck)
    deck.seed.update(reset)
    used = {n for d in deck.devices for n in d[2:]}
    clocks = {k: v for k, v in deck.clocks.items() if k in used}
    print(f'{os.path.basename(args.deck)}: {len(deck.devices)} transistors, {len(clocks)} clocks, {len(deck.seed)} starting '
          f'values; {periods} periods of {deck.ticks} ticks (read in {time.time() - t0:.1f} s)')
    if reset:
        print(f'  {len(reset)} starting values from reset transistors (gates {", ".join(by)}: on at time 0, off after)')
    kept, blocks, boundary = walk.static_blocks(clocks, deck.devices)
    if blocks:
        n = sum(len(ds) for _, ds in blocks)
        print(f'  skipped: {n} transistors in {len(blocks)} static blocks (channels to DC supplies only: CMOS, bias), not walked:')
        for xs, ds in blocks[:10]:
            print(f'    {len(ds):5d} transistors, nodes {", ".join(xs[:4])}{", ..." if len(xs) > 4 else ""}')
        if len(blocks) > 10:
            print(f'    ... {len(blocks) - 10} more')
        for x, names in sorted(boundary.items()):
            print(f'  note: {x}, a node of a static block, gates {len(names)} adiabatic transistors ({", ".join(names[:3])}'
                  f'{", ..." if len(names) > 3 else ""}); walker does not know its value')
        deck.devices = kept
        used = {n for d in kept for n in d[2:]}
        clocks = {k: v for k, v in clocks.items() if k in used}
    if not deck.devices or not clocks:
        raise ValueError('nothing to walk: ' + ('the deck has no transistors' if not deck.devices and not blocks else
                         'every transistor is in a static block (channels to DC supplies only)' if not deck.devices else
                         'no transistor has a channel to a power clock (a voltage source that changes)'))
    if not fam.detect(deck):
        print(f'  note: this deck does not look like the {fam.NAME} family (few transistor nets are dual-rail lines)')
    return deck, fam, periods, clocks


def cmd_check(args) -> int:
    deck, fam, periods, clocks = load(args)
    hold = walk.read_hold(args.deck)
    c = walk.Circuit(clocks, deck.devices, deck.seed, hold, loss=walk.read_loss(args.deck))
    t0 = time.time()
    pic, held, errors, counts = walk.walk(c, periods)
    roots = [e for e in errors if e[4]]
    n_err = sum(1 for e in errors if e[5] == 'error')
    n_warn = sum(1 for e in errors if e[5] == 'warning')
    print(f'walked in {time.time() - t0:.1f} s: {n_err} errors, {n_warn} warnings, {len(roots)} of them roots')
    for p, t, kind, text, root, sev in errors:
        if root or args.all:
            print(f'  period {p} tick {t}  {sev:7s} {kind}{"" if root else " (follow-on)"}: {text}')
    if args.pictograms:
        rx = re.compile(args.pictograms)
        for x in sorted(pic):
            if rx.search(x):
                print(f'  {x:32s} {pic[x]}')
    return 1 if n_err else 0


def cmd_equations(args) -> int:
    deck, fam, periods, clocks = load(args)
    spec = 'auto' if not args.free or args.free == ['auto'] else (args.free[0] if args.free[0] in ('none', 'stems')
                                                                   else args.free)
    groups, ls = fam.variables(deck, spec)
    m = bdd.Manager()
    seed = fam.seed_partitions(deck, m, groups, ls)
    print(f'variables ({len(groups)}, {1 << len(groups)} starting words):')
    for name, bs in groups:
        print(f'  {name:20s} {", ".join(bs)}')
    sc = symbolic.SymCircuit(m, {k: [{s: 1} for s in p] for k, p in clocks.items()}, deck.devices, seed,
                             walk.read_hold(args.deck), loss=walk.read_loss(args.deck))
    t0 = time.time()
    pic, held, errors = symbolic.walk(sc, periods)
    w = sc.w
    n_err = sum(1 for e in errors if e[6] == 'error')
    print(f'walked in {time.time() - t0:.1f} s ({m.size()} BDD nodes): {len(errors)} reports')
    for p, t, kind, text, f, root, sev in errors:
        if args.errors and (root or args.all):
            print(f'  period {p} tick {t}  {sev:7s} {kind}: {text}\n      where {logic.text(m, f)}')
    if errors and not args.errors:
        print('  (--errors lists them, each with the starting words in which it occurs)')
    faulty = w.any(f for *_, f, root, sev in errors if sev == 'error')
    clean = m.not_(faulty)
    subst, care = [], 1
    if faulty == 1:
        print('\nthe walk reports an error in every starting word')
    elif faulty and not args.all_words:
        subst, care = logic.solve(m, clean, fam.solve_order(groups))
        print('\nthe walk is clean in the starting words where')
        for x, g in sorted(subst, key=lambda xg: m.index[xg[0]]):
            print(f'  {x} = {logic.text(m, g, care=care)}')
        if care != 1:
            print(f'  and {logic.text(m, care)}')
    elif faulty:
        print(f'\nthe walk is clean in the starting words where {logic.text(m, clean)}')
    gone = {x for x, _ in subst}
    free = [g for g, _ in groups if g not in gone]
    if subst:
        print(f'independent variables ({len(free)}): {" ".join(free)}; the values below are written in them')
    val = lambda f: logic.substitute(m, f, subst)
    rx = re.compile(args.lines) if args.lines else None
    print('\nline values at their pulses (period.tick = value)' +
          (', in the starting words where the walk is clean:' if subst or care != 1 else ':'))
    last, table = [], {}
    for b, ln in sorted(ls.items()):
        ps = [(t, val(h), val(bad)) for t, h, bad in fam.pulses(m, w, pic, ln, m.not_(faulty) if faulty != 1 else 1)]
        table[b] = ps
        if ps:                                          # every line goes to the Verilog; --lines filters the printing only
            last.append((b, ps[-1][1]))
        if not ps or (rx and not rx.search(b)):
            continue
        cells = []
        for t, h, not_one_hot in ps:
            s = f'{t // sc.n}.{t % sc.n}={logic.text(m, h, care=care)}'
            if m.and_(not_one_hot, care):
                s += f' [not one-hot where {logic.text(m, m.and_(not_one_hot, care))}]'
            cells.append(s)
        print(f'  {b:28s} ' + '   '.join(cells))
    module = re.sub(r'\W', '_', os.path.splitext(os.path.basename(args.deck))[0])
    where = ' (in the starting words where the walk is clean)' if subst or care != 1 else ''
    if args.inputs or args.outputs:
        cell = cell_equations(m, args, ls, table, sc.n, care)
        if cell is None or cell[3]:                     # no pass, or an output the inputs do not determine:
            if args.verilog:                            # no module, and a failing exit status
                print(f'\nno Verilog written to {args.verilog}: '
                      + ('no pass' if cell is None else 'not every output is a function of the inputs'))
            return 1
        if args.verilog:
            ins, outs, dom, _ = cell
            write(args.verilog, logic.verilog(
                args.module or module + '_cell', ins, outs, m,
                f'{os.path.basename(args.deck)}: the outputs as functions of the inputs, over all passes of the walk{where}.\n'
                + (f'Only the input words where {logic.text(m, dom)} occur; elsewhere the outputs are free.\n'
                   if dom != 1 else '') + 'Written by walker.py equations.', care=dom), len(ins), len(outs))
    elif args.verilog:
        if not last:                                    # a module with no outputs is no result
            print(f'\nno Verilog written to {args.verilog}: no line pulses in the walk, so the module would have no outputs')
            return 1
        write(args.verilog, logic.verilog(
            args.module or module, free, last, m,
            f'{os.path.basename(args.deck)}: each line at its last pulse in {periods} periods, as a function of the\n'
            f'starting values of the lines in flight{where}.\n' +
            (f'Only the starting words where {logic.text(m, care)}; elsewhere the outputs are free.\n' if care != 1 else '')
            + 'Written by walker.py equations.', care=care), len(free), len(last))
    return 1 if faulty == 1 else 0


def write(path, text, n_in, n_out):
    with open(path, 'w') as f:
        f.write(text)
    print(f'\nwrote {path}: {n_in} inputs, {n_out} outputs')


def _named(items, ls, what):
    out = []
    for item in items or ():
        for tok in item.split(','):
            tok = tok.strip()
            if not tok:
                continue
            name, eq, line = tok.partition('=')
            if not eq:
                name, line = tok.rsplit('.', 1)[-1], tok
            line = line.strip().lower()
            if line not in ls:
                raise ValueError(f'{what} {line}: not a line of this deck (give the net name without its rail letter)')
            out.append((name.strip(), line))
    return out


def cell_equations(m, args, ls, table, n, care):
    """the outputs as functions of the inputs: in each pass (a period in which every input line pulses), the inputs' values
    become variables named for them, and each output's next pulse is written in those variables"""
    ins, outs = _named(args.inputs, ls, 'input'), _named(args.outputs, ls, 'output')
    if not ins or not outs:
        raise ValueError('--inputs and --outputs go together')
    seen = {}
    for name, line in ins + outs:                       # one name, one signal: an input and an output named alike would
        v = logic.ident(name)                           # share a port of the module
        if v in seen:
            raise ValueError(f'{seen[v]} and {name}={line} would be the same port {v}: give them different names')
        seen[v] = f'{name}={line}'
    walk_vars = list(m.names)
    for name, _ in ins:
        if name in m.index:
            raise ValueError(f'input name {name} is also a variable of the walk: name it NAME=LINE')
        m.add(name)
    print(f'\nthe cell: outputs {", ".join(o for o, _ in outs)} as functions of inputs {", ".join(i for i, _ in ins)}')
    total = {o: 0 for o, _ in outs}
    dom_all, bad, passes, shown, nf = 0, 0, 0, [], set()
    for p in range(max((t // n for ps in table.values() for t, *_ in ps), default=-1) + 1):
        got = [next(((t, h) for t, h, _ in table[line] if t // n == p), None) for _, line in ins]
        if None in got:
            continue
        t_in = max(t for t, _ in got)
        rel = m.all([care] + [m.not_(m.xor(m.var(name), h)) for (name, _), (_, h) in zip(ins, got)])
        dom = m.exists(rel, walk_vars)
        if dom == 0:
            continue
        cells = []
        for o, line in outs:
            nxt = next(((t, h) for t, h, _ in table[line] if t > t_in), None)
            if nxt is None:
                cells = None
                break
            hi = m.exists(m.and_(rel, nxt[1]), walk_vars)
            lo = m.exists(m.and_(rel, m.not_(nxt[1])), walk_vars)
            if m.and_(hi, lo):
                cells.append(f'{o} = not a function of the inputs where {logic.text(m, m.and_(hi, lo))}')
                bad = 1
                nf.add(o)
                continue
            clash = m.or_(m.and_(hi, m.and_(dom_all, m.not_(total[o]))), m.and_(lo, m.and_(dom_all, total[o])))
            if clash:
                cells.append(f'{o} differs from an earlier pass where {logic.text(m, clash)}')
                bad = 1
            total[o] = m.or_(total[o], hi)
            cells.append(f'{o} = {logic.text(m, hi, care=dom)}')
        if cells is None:
            continue
        passes += 1
        dom_all = m.or_(dom_all, dom)
        body = (f'inputs at tick {t_in % n}, ' +
                ('every input word' if dom == 1 else f'{m.count(dom, [i for i, _ in ins])} input words'), cells)
        if shown and shown[-1][1] == body:
            shown[-1][0].append(p)
        else:
            shown.append(([p], body))
    for ps, (head, cells) in shown:
        print(f'  pass{"es" if len(ps) > 1 else ""} {ps[0]}{"-" + str(ps[-1]) if len(ps) > 1 else ""} ({head}):')
        for c in cells:
            print('    ' + c)
    if not passes:
        print('  no pass: the inputs never all pulse in one period with a later pulse on every output')
        return None
    words = m.count(dom_all, [i for i, _ in ins])
    print(f'  over all {passes} passes ({words} of {1 << len(ins)} input words occur):')
    for o, _ in outs:
        print(f'    {o} = ' + ('not a function of the inputs (see above)' if o in nf
                                else logic.text(m, total[o], care=dom_all)))
    if bad:
        print('  (some outputs are not functions of the inputs, or differ between passes: see above)')
    return [i for i, _ in ins], [(o, total[o]) for o, _ in outs], dom_all, bad


def cmd_annotate(args) -> int:
    import annotate
    import ip
    fam = importlib.import_module('family_' + args.family)
    defs = dict(d.partition('=')[::2] for d in args.define or ())
    with_files = list(args.with_file or ())
    if not with_files:                                  # 2L.cir's PASS and PHAS2, where the library uses them
        for d in [os.path.dirname(os.path.abspath(args.deck))] + spice._search(args.deck, args.include or ()):
            p = os.path.join(d, '2L.cir')
            if os.path.isfile(p) and os.path.abspath(p) != os.path.abspath(args.deck):
                with_files.append(p)
                break
    top, subs, own = spice.library(args.deck, args.include or (), with_files)
    text = annotate.read_text(args.deck)
    decl = fam.decls(text.splitlines())
    if not args.conventions:                             # DECK_conventions.txt beside DECK.cir is read on its own
        c = os.path.splitext(args.deck)[0] + '_conventions.txt'
        if os.path.exists(c):
            args.conventions = c
            print(f'conventions from {c}')
    if args.conventions:
        for k, v in fam.decls(annotate.read_text(args.conventions).splitlines()).items():
            decl.setdefault(k, {}).update(v)
    written = {n.lower(): n for n, _ in annotate.subckts(annotate.strip(text))}
    rx = re.compile(args.cells, re.I) if args.cells else None
    print(f'{os.path.basename(args.deck)}: {len(own)} subcircuits' +
          (f' (definitions also from {", ".join(os.path.basename(w) for w in with_files)})' if with_files else ''))
    cache = {}
    if args.results and os.path.isfile(args.results):
        with open(args.results) as f:
            cache = json.load(f)
    blocks, modules, bad, reused = {}, [], 0, 0
    for n in own:
        name = written.get(n, n)
        if rx and not rx.search(name):
            continue
        d = {**decl.get('', {}), **decl.get(n, {})}
        try:
            cell = spice.read_subckt(top, subs, n, defs)
        except spice.DeckError as e:
            cell = None
            r = ip.Result(name)
            r.skip = str(e)
        key = None
        if cell is not None:                            # what a cell's result depends on: its transistors, ports, declaration
            key = hashlib.sha256(json.dumps(['module-conditions-3', args.family, name, cell.ports, cell.joined, cell.sources, sorted(cell.devices), sorted(cell.seed.items()),
                                             sorted(d.items()), args.equations, args.verilog, args.words]).encode()).hexdigest()
        saved = bool(key and key in cache)
        if saved:
            got = cache[key]
            reused += 1
        else:
            if cell is not None:
                r = ip.walk_cell(cell, fam, d, name, words=args.words)
            got = {'block': annotate.block(r, args.equations, args.verilog), 'report': _report(r, name),
                   'module': (logic.verilog(r.name, r.inputs, r.equations, r.m, care=r.care, comment=_conditions(r))
                              if not r.skip and not r.everywhere else None),
                   'bad': bool(r.skip or r.everywhere or r.interfere or r.problems or r.stateless is False or
                               any(x and g in (0, 1) for x, g in r.requires))}
            if key:
                cache[key] = got
        blocks[name] = got['block']
        if got['module']:
            modules.append(got['module'])
        bad += got['bad']
        lines = list(got['report'])
        if saved:
            lines[0] += '   (saved result)'
        print('\n'.join(lines))
    if not blocks:                                      # a mistyped --cells, or a deck with no subcircuits: nothing
        print(f'error: no subcircuit to walk' + (f' matches --cells {args.cells}' if rx else ''), file=sys.stderr)
        return 1                                        # walked is no result, and no file is written
    if args.results:
        with open(args.results, 'w') as f:
            json.dump(cache, f)
        print(f'{args.results}: {reused} of {len(blocks)} cells from saved results')
    out = args.out or os.path.join('out', os.path.basename(args.deck))
    if os.path.abspath(out) == os.path.abspath(args.deck):
        print('error: annotate writes a copy; give --out another file', file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    new = annotate.write(text, blocks)
    with open(out, 'wb') as f:
        f.write(new.encode('utf-8', 'surrogateescape'))
    print(f'wrote {out}: {len(blocks)} blocks; removing them gives back {os.path.basename(args.deck)}')
    if args.verilog:
        vpath = os.path.splitext(out)[0] + '.v'
        with open(vpath, 'w') as f:
            f.write(f'// {os.path.basename(args.deck)}: the subcircuits walked by walker.py annotate, each module from its '
                    'transistors.\n\n' + '\n'.join(modules))
        print(f'wrote {vpath}')
    return 1 if bad else 0


def _conditions(r):
    """the comment above a cell's Verilog module: the conditions under which the module is the circuit ('' when none),
    so that a reader of the .v file alone does not take a conditional function for an unconditional one"""
    lines = [f'requires {x + " = " if x else ""}{logic.text(r.m, g, care=r.care if x else 1)}' for x, g in r.requires]
    if r.interfere:
        lines.append(f'successive words interfere: a word is clean only where {logic.text(r.m, r.interfere)}')
    elif r.stateless is False:
        lines.append('keeps state from one word to the next: these are the outputs of the first word only')
        lines += r.state
    elif r.stateless is None:                            # --words 1: the module is the first word's function only
        lines.append('one word walked (--words 1): the outputs of the first word; whether a word leaves state for the next, '
                     'and so whether later words give the same function, was not checked')
    lines += r.problems
    if not lines:
        return ''
    head = [f'walker: {r.name} is this function only under the conditions below (see the annotated deck);']
    if r.care != 1:
        head.append('outside them the assignments were simplified freely and are not the circuit\'s outputs.')
    return '\n'.join(head + ['  ' + x for x in lines])


def _report(r, name):
    """the terminal lines for one cell"""
    if r.skip:
        return [f'  {name:14s} not walked: {r.skip}']
    fixed = any(x and g in (0, 1) for x, g in r.requires)   # works only with an input held at a constant
    flag = 'errors in every word' if r.everywhere else 'interference' if r.interfere else ('problems' if r.problems else
                                                                                       ('keeps state' if r.stateless is False else
                                                                                        'input fixed' if fixed else 'ok'))
    eqs = '   '.join(f'{o} = {logic.text(r.m, f, care=r.care)}' for o, f in r.equations)
    if len(eqs) > 300:                              # the annotation, or `equations --outputs`, has them in full
        eqs = eqs[:300] + f' ... ({len(r.equations)} outputs)'
    out = [f'  {name:14s} {flag:12s} {r.seconds:5.1f} s   {eqs}']
    for x, g in r.requires:
        out.append(f'  {"":14s} requires {x + " = " if x else ""}{logic.text(r.m, g, care=r.care if x else 1)}')
    if r.interfere:
        out.append(f'  {"":14s} words interfere: clean only where {logic.text(r.m, r.interfere)}')
    for line in r.problems + r.state[:3] + (r.errors[:3] if r.everywhere or r.interfere else []):
        out.append(f'  {"":14s} {line}')
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0], formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name, fn in (('check', cmd_check), ('equations', cmd_equations)):
        p = sub.add_parser(name)
        p.add_argument('deck')
        p.add_argument('-D', '--define', action='append', metavar='NAME=VALUE', help='override a deck parameter')
        p.add_argument('-I', '--include', action='append', metavar='DIR', help='a folder to look in for .include files')
        p.add_argument('--family', default='2lal', help='the family module (family_<name>.py)')
        p.add_argument('--periods', type=int, help='periods to walk (default: the deck\'s periods parameter)')
        p.add_argument('--all', action='store_true', help='show follow-on reports too')
        p.set_defaults(fn=fn)
        if name == 'check':
            p.add_argument('--pictograms', metavar='REGEX', help='print the pictograms of the nodes that match')
        else:
            p.add_argument('--free', action='append', metavar='auto|stems|none|NAME=LINE[,LINE...]')
            p.add_argument('--lines', metavar='REGEX', help='print only the lines that match (the Verilog keeps every line)')
            p.add_argument('--verilog', metavar='FILE')
            p.add_argument('--module', metavar='NAME', help='the Verilog module name')
            p.add_argument('--inputs', action='append', metavar='[NAME=]LINE,...',
                           help="a cell's input lines: its outputs are written as functions of these")
            p.add_argument('--outputs', action='append', metavar='[NAME=]LINE,...', help="the cell's output lines")
            p.add_argument('--errors', action='store_true', help='list the errors (roots; with --all, every report)')
            p.add_argument('--all-words', action='store_true',
                           help='equations over every starting word, not only those in which the walk is clean')
    p = sub.add_parser('annotate', help="a copy of a library with each subcircuit's equations and Verilog as comments")
    p.add_argument('deck')
    p.add_argument('-D', '--define', action='append', metavar='NAME=VALUE', help="override a subcircuit parameter")
    p.add_argument('-I', '--include', action='append', metavar='DIR', help='a folder to look in for .include files')
    p.add_argument('--family', default='2lal', help='the family module (family_<name>.py)')
    p.add_argument('--out', metavar='FILE', help='the annotated copy (default: out/<deck>)')
    p.add_argument('--equations', action='store_true', help='write the equations')
    p.add_argument('--verilog', action='store_true', help='write Verilog modules (and <out>.v)')
    p.add_argument('--cells', metavar='REGEX', help='only the subcircuits whose names match')
    p.add_argument('--conventions', metavar='FILE', help='`* walker:` lines for a deck that cannot carry them')
    p.add_argument('--words', type=int, metavar='K', help='give only the first K words of inputs variables (1: the '
                   'equations alone, far fewer BDD nodes, state not checked; default: every word walked)')
    p.add_argument('--results', metavar='FILE', help='saved results: cells unchanged since they were saved are not walked again')
    p.add_argument('--with', dest='with_file', action='append', metavar='FILE',
                   help='another file whose subcircuits the library uses (default: a 2L.cir found beside it)')
    p.set_defaults(fn=cmd_annotate)
    args = ap.parse_args(argv)
    try:
        return args.fn(args)
    except (spice.DeckError, ValueError) as e:
        print(f'error: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
