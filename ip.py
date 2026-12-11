"""ip.py -- a subcircuit walked alone, as IP: its equations, its requirements, and whether it keeps state.

The family module supplies the cell's interface (which ports are inputs and outputs, and when) and its environment (clocks,
sources that set the inputs, the stage that takes the outputs). The inputs take a variable in every group of four ticks:
a in group 0, a{1} in group 1, and so on. The walk is symbolic, so one walk covers every input word. From it:
  * each output's equation: its value in group 0, which must depend on group 0's inputs only;
  * requirements: the input words in which the walk reports errors, written as relations (L4_ANDU: yi = ai & bi);
  * stateless: each output in group 1 is its group-0 equation of group 1's inputs, and in the last group no node depends on
    group 0's inputs any more; otherwise the cell keeps state, and its outputs are written across groups (y{k+1} = ...).

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import time
from typing import Dict, List, Optional

import bdd
import logic
import symbolic

HIGH = ('^', '-')


class Result:
    def __init__(self, name):
        self.name = name                        # the subcircuit's name as the deck writes it
        self.skip: Optional[str] = None         # why it was not walked
        self.io = None
        self.inputs: List[str] = []
        self.outputs: List[tuple] = []          # (name, tick)
        self.equations: List[tuple] = []       # (output, function), in group-0 variables
        self.texts: List[tuple] = []            # (output, equation text)
        self.requires: List[tuple] = []        # (variable, function): variable = function; (None, f): f must hold
        self.everywhere = False                 # errors in every input word
        self.interfere = 0                      # the words in which the walk is clean, where that spans several groups
        self.errors: List[str] = []             # root errors, with their words
        self.problems: List[str] = []           # findings about the outputs (one-hot, complement, later inputs)
        self.stateless = True
        self.state: List[str] = []
        self.care = 1
        self.m = None
        self.seconds = 0.0
        self.nodes = 0


def _high(w, part):
    return w.where(part, lambda s: s in HIGH)


def _low(w, part):
    return w.where(part, lambda s: s in ('v', '_'))


def _rename(m, f, inputs, a, b):
    """f with each input's group-a variable replaced by its group-b variable"""
    fam = __import__('family_2lal')
    for x in inputs:
        f = m.compose(f, fam.var(x, a), m.var(fam.var(x, b)))
    return f


def dfs_order(io, devices):
    """the inputs in the order a depth-first search from the outputs meets them: through every transistor's terminals, not
    through clocks and rails, from each output's T rail in turn, outputs that carry an input along (named like one) last.
    Inputs that meet in one gate then sit together in the BDD's variable order: o64 (the OR of a0&b0, a1&b1, ...) needs
    2^n nodes with all the a's first, and a few per product with each pair together. The default; `order=ports` declares
    the ports' order instead."""
    stop = set(io.clocks) | set(io.rails) | {'0'}
    adj: Dict[str, List[str]] = {}
    for _, _, g, d, s in devices:
        for a in (g, d, s):
            for b in (g, d, s):
                if a != b and a not in stop and b not in stop:
                    adj.setdefault(a, []).append(b)
    rail_of = {}
    for p in io.inputs:
        for x in (p.line.t, p.line.c, p.line.nt, p.line.nc):
            if x:
                rail_of[x] = p
    stems = {p.name[:-1] for p in io.inputs}
    seen, order, got = set(), [], set()
    for p in sorted(io.outputs, key=lambda q: q.name[:-1] in stems):
        stack = [p.line.t]
        while stack:
            x = stack.pop()
            if x in seen:
                continue
            seen.add(x)
            q = rail_of.get(x)
            if q is not None and q.name not in got:
                got.add(q.name)
                order.append(q)
            stack.extend(reversed(adj.get(x, [])))
    return order + [q for q in io.inputs if q.name not in got]


def walk_cell(cell, fam, decl: Dict[str, str], name: str = "", groups: Optional[int] = None, progress=None,
              words: Optional[int] = None) -> Result:
    """words: how many groups get variables (default all); with 1 the walk gives the equations and requirements but
    cannot tell whether the cell keeps state (r.stateless is None), and needs far fewer BDD nodes"""
    r = Result(name or cell.name)
    t0 = time.time()
    try:
        io = fam.interface(cell.ports, decl)
    except fam.Skip as e:
        r.skip = str(e)
        return r
    order = decl.get('order', 'dfs')                    # the BDD's variable order; the ports keep their own order
    in_ports = list(io.inputs)
    if order == 'dfs':
        io.inputs = dfs_order(io, cell.devices + list(io.devices))
    elif order != 'ports':
        r.skip = f'order={order}: ports or dfs'
        return r
    r.io = io
    r.inputs = [p.name for p in io.inputs]
    for g in getattr(cell, 'joined', []):           # walked alone, each port is driven by itself: a short between two of
        r.problems.append(f'ports {", ".join(g)} are one net inside the cell (a wire, a low resistance or a 0 V source '
                          'joins them); walked alone, each is driven on its own, so the join is not checked')   # them would not show
    for x in getattr(cell, 'sources', []):          # walked alone, the ports are the cell's only drivers
        r.problems.append(f'source {x} inside the cell: walked alone, walker does not read it (check the cell in a deck)')
    if any(p.tick is None for p in io.outputs):
        _find_ticks(cell, fam, io)
    latency = max(p.tick for p in io.outputs)
    G = groups or latency // 4 + 3
    m = bdd.Manager()
    clocks, devices, seed, hold, rules, names = fam.environment(m, io, G, words=words)
    nets = {x for d in cell.devices for x in d[2:]} | {x for d in devices for x in d[2:]}

    class _D:                                       # what fam.lines needs
        pass
    d = _D()
    d.devices, d.seed, d.clocks = cell.devices + devices, {}, clocks
    for ln in fam.lines(d).values():                # every line starts at rest, then the cell's own .ic
        for rail in (ln.t, ln.nt):
            if rail and rail in nets:
                seed.setdefault(rail, 0)
        for rail in (ln.c, ln.nc):
            if rail and rail in nets:
                seed.setdefault(rail, 1)
    seed.update({k: v for k, v in cell.seed.items()})
    sc = symbolic.SymCircuit(m, clocks, cell.devices + devices, {x: {v: 1} for x, v in seed.items()}, hold, rules)
    pic, held, errors = symbolic.walk(sc, 1, progress=progress)
    w = sc.w
    r.m, r.nodes = m, m.size()
    faulty = w.any(f for *_, f, root, sev in errors if sev == 'error')
    order = [x for g in reversed(range(len(names))) for x in reversed(names[g])]
    multi = len(names) >= 2
    subst, care = ([], 1) if faulty in (0, 1) else logic.solve(m, m.not_(faulty), order)
    r.care = care
    g0 = set(names[0])
    if faulty == 1:
        r.everywhere = True
    for x, g in sorted(subst, key=lambda xg: m.index[xg[0]]):
        if x in g0 and set(m.support(g)) <= g0:
            r.requires.append((x, g))
    if care != 1:
        if set(m.support(care)) - g0:
            r.interfere = care                  # whether a word is clean depends on the words around it
            r.stateless = False
        else:
            r.requires.append((None, care))
    for p, t, kind, text, f, root, sev in errors:
        if sev == 'error' and root:
            r.errors.append(f'tick {t} {kind}: {text}' + ('' if f == 1 else f' (where {logic.text(m, f)})'))
    val = lambda f: logic.substitute(m, f, subst)
    clean = m.not_(faulty) if faulty != 1 else 1
    for p in io.outputs:
        ln = p.line
        vals = []
        for g in range(2):
            ft = p.tick + 1 + 4 * g
            h = val(m.and_(_high(w, pic[ln.t][ft]), clean))
            vals.append(h)
            if ln.nt:
                hn = val(m.and_(_high(w, pic[ln.nt][ft]), clean))
                bad = m.and_(m.not_(m.xor(h, hn)), care)
                if bad and g == 0:
                    r.problems.append(f'{p.name}: the line and its negation are not one-hot where {logic.text(m, bad)}')
            cl = val(m.and_(_low(w, pic[ln.c][ft]), clean))
            bad = m.and_(m.xor(h, cl), care)
            if bad and g == 0:
                r.problems.append(f'{p.name}: {ln.c} is not the complement of {ln.t} where {logic.text(m, bad)}')
        h0, h1 = vals
        later = [x for x in m.support(m.simplify(h0, care)) if x not in g0]
        if later:
            r.problems.append(f'{p.name}: depends on a later input ({", ".join(later)})')
        r.outputs.append((p.name, p.tick))
        r.equations.append((p.name, h0))
        r.texts.append((p.name, logic.text(m, h0, care=care)))
        if multi and not r.interfere and m.and_(m.xor(h1, _rename(m, h0, r.inputs, 0, 1)), care):
            r.stateless = False
            r.state.append(f'{p.name}{{k+1}} = ' + _across(m, h1, r.inputs, care))
    last = range(4 * (G - 1), 4 * G) if multi and not r.interfere else range(0)
    if not multi:
        r.stateless = None
    for x in sorted(pic):
        for t in last:
            sup = set()
            for f in pic[x][t].values():
                sup |= set(m.support(m.simplify(val(f), care)))
            if sup & g0:
                r.stateless = False
                r.state.append(f'{x} still depends on group 0 ({", ".join(sorted(sup & g0))}) at tick {t}')
                break
    io.inputs = in_ports                                # reports and Verilog list the inputs in port order
    r.inputs = [p.name for p in in_ports]
    r.seconds = time.time() - t0
    return r


def _across(m, f, inputs, care):
    """f, a function of groups 0 and 1, written with k for group 0 and k+1 for group 1"""
    fam = __import__('family_2lal')
    s = logic.text(m, f, care=care)
    import re
    for x in sorted(inputs, key=len, reverse=True):
        s = re.sub(rf'(?<![\w.{{]){re.escape(fam.var(x, 1))}', f'{x}{{k+1}}', s)
        s = re.sub(rf'(?<![\w.{{]){re.escape(x)}(?![\w{{])', f'{x}{{k}}', s)
    return s


def _find_ticks(cell, fam, io):
    """the tick of each output whose tick is not declared: walk without the output stage and take the first pulse"""
    m = bdd.Manager()
    G = 3
    clocks, devices, seed, hold, rules, names = fam.environment(m, io, G, stage=False)
    sc = symbolic.SymCircuit(m, clocks, cell.devices + devices, {x: {v: 1} for x, v in {**seed, **cell.seed}.items()},
                             hold, rules)
    pic, _, _ = symbolic.walk(sc, 1)
    w = sc.w
    for p in io.outputs:
        if p.tick is not None:
            continue
        for t in range(4 * G):
            if any(r and _high(w, pic[r][t]) for r in (p.line.t, p.line.nt)):
                p.tick = t - 1
                break
        else:
            raise fam.Skip(f'{p.name}: never pulses; declare its tick ({p.name}@N)')
