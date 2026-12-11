"""symbolic.py -- the walker (walk.py) on every word at once.

A word is an assignment to the variables: the starting values the circuit is given (the bits of its input word, its starting
state), or anything else that tells one run from another. Every value the walker keeps per word becomes a partition:
{value: the words in which it has that value}, each a BDD, disjoint and together covering every word. A node's symbol, its
level, a channel's state are partitions; taint and the like are single functions. Each statement of walk.py's tick runs on
all words at once: a branch splits the words, an assignment moves the words that take it, a loop runs on the words for which
it is still running. So for every word the symbolic walk does exactly what walk.walk does on that word, and it reports each
error with the words in which it occurs. check() runs both and compares them word by word.

Rule modules (walk.Rule) take part through two more hooks, the symbolic forms of check and settle:
  check_words(c, t, sym, A, report, quiet)      report(words, kind, text, nodes)
  settle_words(c, t, x, sym_x) -> [(level, words)]

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import collections
import os
import sys
from typing import Dict, List, Optional, Sequence, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import walk as W                                                       # noqa: E402
from bdd import Manager                                                # noqa: E402

START, END, FLAT, RAMPS, WELL, E, G, S = W.START, W.END, W.FLAT, W.RAMPS, W.WELL, W.E, W.G, W.S
NEED = {'v': {'n'}, '^': {'p'}, '/': {'n', 'p'}, '\\': {'n', 'p'}}
KIND = {'n': 'nFET', 'p': 'pFET'}


class Words:
    """The BDD manager with partition helpers. A partition is a dict {value: function}, no zero functions, covering 1."""

    def __init__(self, m: Manager):
        self.m = m
        self.AND, self.OR, self.NOT = m.and_, m.or_, m.not_

    def any(self, fs) -> int:
        r = 0
        for f in fs:
            r = self.OR(r, f)
        return r

    def all(self, fs) -> int:
        r = 1
        for f in fs:
            r = self.AND(r, f)
            if not r:
                return 0
        return r

    def where(self, part: dict, pred) -> int:
        """the words in which the partition's value satisfies pred"""
        return self.any(f for v, f in part.items() if pred(v))

    def cases(self, cond: int, *parts):
        """[(f, v1, v2, ...)]: the nonzero splits of cond by the partitions' values (a snapshot)"""
        out = [(cond,)]
        for p in parts:
            nxt = []
            for c, *vs in out:
                for v, f in p.items():
                    g = self.AND(c, f)
                    if g:
                        nxt.append((g, *vs, v))
            out = nxt
        return out

    def move(self, part: dict, cond: int, new) -> None:
        """the words of cond take the value new"""
        if not cond:
            return
        keep = self.NOT(cond)
        for v in list(part):
            if v == new:
                continue
            f = self.AND(part[v], keep)
            if f:
                part[v] = f
            else:
                del part[v]
        part[new] = self.OR(part.get(new, 0), cond)


def key(part: dict):
    return tuple(sorted(((repr(v), f) for v, f in part.items())))


class SymCircuit:
    """walk.Circuit, with each clock's pictogram a partition per tick ({raw symbol: words}) and each seed a partition
    ({0, 1, None: words}). Devices, rule modules and HOLD lines are the same in every word."""

    def __init__(self, m: Manager, clocks: Dict[str, List[dict]], devices, seed: Dict[str, dict], hold=None, rules=(),
                 loss=None):
        self.w = Words(m)
        lens = {len(p) for p in clocks.values()}
        if len(lens) != 1:
            raise ValueError(f'clock pictograms of different lengths: {sorted(lens)}')
        self.n = lens.pop()
        self.raw = clocks
        w = self.w
        self.clocks = {}
        for k, ticks in clocks.items():
            out = []
            for p in ticks:
                q = {}
                for s, f in p.items():
                    s2 = FLAT.get(s, s)
                    q[s2] = w.OR(q.get(s2, 0), f)
                out.append(q)
            self.clocks[k] = out
        fake = {k: 'v' * self.n for k in clocks}                    # the structure only: channels, nodes, touch, allow
        base = W.Circuit(fake, devices, {}, hold, rules, loss)
        self.loss = base.loss
        self.chans, self.order, self.nodes, self.touch, self.rules = base.chans, base.order, base.nodes, base.touch, base.rules
        self.seed = {x: dict(seed.get(x, {None: 1})) for x in self.nodes}
        # The intent rule: a node with a channel to a clock that never changes (in a word) is clamped in that word.
        const = {}
        for k, ticks in self.clocks.items():
            const[k] = w.any(w.AND(f, w.all(p.get(s, 0) for p in ticks[1:])) for s, f in ticks[0].items())
        def held_off(kind, g):                                  # a gate at its off level in every tick of every word
            o = 'v' if kind == 'n' else '^'
            return g in self.clocks and all(p.get(o, 0) == 1 for p in self.clocks[g])
        self.clamped = collections.defaultdict(int)
        for ch in self.chans:
            if all(held_off(kind, g) for kind, g, _ in self.chans[ch]):
                continue                                        # a channel held off throughout clamps nothing
            for x in ch:
                if x not in clocks:
                    for o in ch:
                        if o in clocks:
                            self.clamped[x] = w.OR(self.clamped[x], const[o])
        # allow: {node: {limit or None: words}}; HOLD lines override, in order, in every word
        self.allow: Dict[str, dict] = {}
        for x, f in self.clamped.items():
            if f:
                self.allow[x] = {0: f} if f == 1 else {0: f, 'absent': w.NOT(f)}
        import re
        for pattern, ticks in hold or ():
            rx = re.compile(pattern)
            for x in self.nodes:
                if rx.search(x):
                    self.allow[x] = {ticks: 1}


def walk(c: SymCircuit, periods: int = 2, warm: int = 0, progress=None):
    """walk.walk on every word. Returns (pic, held, errors):
      pic     {node: [partition of the drawn symbol, per reported tick]}
      held    {node: [function: undriven, per reported tick]}
      errors  [(period, tick, kind, text, words, root words, severity)], each (kind, text) once per word"""
    w = c.w
    A = {x: dict(c.seed[x]) for x in c.nodes}
    pic = {x: [] for x in c.nodes}
    held = {x: [] for x in c.nodes}
    errors, seen = [], {}
    run = {x: {0: 1} for x in c.allow}
    T = {x: 0 for x in c.nodes}
    for period in range(-warm, periods):
        quiet = period < 0
        for t in range(c.n):
            _tick(c, A, T, t, period, quiet, pic, held, errors, seen)
            if not quiet:
                _floating(c, held, run, period, t, errors, seen, T)
            m = c.w.m
            if len(m.memo) > MEMO:                  # the operation cache: only a shortcut, so it may be dropped at any time
                m.memo.clear()
            if progress:
                progress(period, t, m)
    return pic, held, errors


MEMO = 1_000_000


def _floating(c, held, run, period, t, errors, seen, T):
    w = c.w
    for x, lim in c.allow.items():
        on = w.where(lim, lambda n: n not in (None, 'absent'))        # the words in which x has a limit
        if not on:
            continue
        h = held[x][-1]
        new = {}
        for f, r in w.cases(1, run[x]):
            for g, v in ((w.AND(f, w.AND(on, h)), r + 1), (w.AND(f, w.AND(on, w.NOT(h))), 0), (w.AND(f, w.NOT(on)), r)):
                if g:
                    new[v] = w.OR(new.get(v, 0), g)
        run[x] = new
        for f, n, r in w.cases(1, lim, run[x]):
            if n in (None, 'absent') or not r > n:
                continue
            for g, cl in ((w.AND(f, c.clamped[x]), True), (w.AND(f, w.NOT(c.clamped[x])), False)):
                if not g:
                    continue
                why = 'it has a channel to a DC supply' if cl and n == 0 else 'its HOLD allowance'
                text = f'{x}: undriven longer than {n} ticks ({why})'
                g2 = w.AND(g, w.NOT(seen.get(('floating', text), 0)))
                if g2:
                    seen[('floating', text)] = w.OR(seen.get(('floating', text), 0), g2)
                    errors.append((period, t, 'floating', text, g2, w.AND(g2, w.NOT(T[x])), 'warning'))


def _tick(c, A, T, t, period, quiet, pic, held, errors, seen):
    w = c.w
    AND, OR, NOT = w.AND, w.OR, w.NOT
    clocks = c.clocks
    A0, T0 = {x: dict(p) for x, p in A.items()}, dict(T)
    pend = []                                   # (kind, text, nodes, follow, words)
    guessed = collections.defaultdict(int)
    sym = {k: dict(p[t]) for k, p in clocks.items()}
    for x in c.nodes:
        sym[x] = {None: 1}
    memo_dev, memo_ch = {}, {}

    def report(cond, kind, text, nodes=(), follow=False):
        if not quiet and cond:
            pend.append((kind, text, tuple(nodes), follow, cond))

    def device(kind, g):
        want = 1 if kind == 'n' else 0
        if g in clocks:
            k = (kind, g)
            if k not in memo_dev:
                out = {}
                for f, s in w.cases(1, sym[g]):
                    v = 'on' if want in (START[s], END[s]) else 'off'
                    out[v] = OR(out.get(v, 0), f)
                memo_dev[k] = out
            return memo_dev[k]
        k = (kind, key(A[g]), key(sym[g]))
        if k in memo_dev:
            return memo_dev[k]
        out = {}
        for f, a, s in w.cases(1, A[g], sym[g]):
            if a == E or s == E:
                v = 'amb'
            elif a == want:
                v = 'on'
            elif s in START and want in (START[s], END[s]):
                v = 'on'
            elif a == G or s == S:
                v = 'maybe'
            else:
                v = 'off'
            out[v] = OR(out.get(v, 0), f)
        memo_dev[k] = out
        return out

    def opening(kind, g):
        want = 1 if kind == 'n' else 0
        return w.where(sym[g], lambda s: s in RAMPS and END[s] != want)

    def channel(ch):
        devs = [(kind, device(kind, g)) for kind, g, _ in c.chans[ch]]
        k = tuple((kind, key(p)) for kind, p in devs)
        if k in memo_ch:
            return memo_ch[k]

        def kind_of(n, p):
            return 'on' if n and p else 'n' if n else 'p' if p else 'off'

        def flags(ons):
            n = w.any(f for kind, p in devs if kind == 'n' for s, f in p.items() if s in ons)
            p = w.any(f for kind, p in devs if kind == 'p' for s, f in p.items() if s in ons)
            return n, p
        lo, hi, mid = flags(('on',)), flags(('on', 'amb', 'maybe')), flags(('on', 'amb'))
        out = {}
        for f, ln, lp, hn, hp, mn, mp in w.cases(1, *({True: x, False: NOT(x)} for x in (*lo, *hi, *mid))):
            a, b = kind_of(ln, lp), kind_of(hn, hp)
            v = a if a == b else 'amb' if kind_of(mn, mp) != a else 'maybe'
            out[v] = OR(out.get(v, 0), f)
        out = {v: f for v, f in out.items() if f}
        memo_ch[k] = out
        return out

    def chan_in(ch, ks):
        return w.where(channel(ch), lambda k: k in ks)

    def strands(ch):
        ons = [(device(kind, g).get('on', 0), opening(kind, g)) for kind, g, _ in c.chans[ch]]
        return AND(w.any(o for o, _ in ons), w.all(OR(NOT(o), op) for o, op in ons))

    def put(z, val, cond, why=''):
        if z in clocks or not cond:
            return 0
        ch = 0
        for f, cur in w.cases(cond, sym[z]):
            if cur == val or cur == E:
                continue
            if val == E or cur is None:
                w.move(sym[z], f, val)
                ch = OR(ch, f)
            elif cur == S:
                report(f, 'stranded meets drive', f'{z}: stranded, then driven {val}{why}', (z,), True)
                guessed[z] = OR(guessed[z], f)
                w.move(sym[z], f, val)
                ch = OR(ch, f)
            elif val == S:
                report(f, 'stranded meets drive', f'{z}: driven {cur}, also reached by stranded charge{why}', (z,), True)
                guessed[z] = OR(guessed[z], f)
            else:
                w.move(sym[z], f, E)
                ch = OR(ch, f)
        return ch

    def drive(active):
        changed = active
        while changed:
            act, changed = changed, 0
            for ch in c.order:
                a, b = ch
                for f1, k in w.cases(act, channel(ch)):
                    if k in ('off', 'maybe'):
                        continue
                    for f, p, q in w.cases(f1, sym[a], sym[b]):
                        if p is None and q is None:
                            continue
                        if k == 'amb' or p == E or q == E:
                            changed = OR(changed, OR(put(a, E, f), put(b, E, f)))
                            continue
                        if p is not None and q is not None:
                            if p != q and not quiet:
                                report(f, 'conflict', f'{a} ({p}) and {b} ({q}) through a channel that is {k}',
                                       (a, b) + tuple(g for _, g, _ in c.chans[ch]))
                                changed = OR(changed, OR(put(a, E, f), put(b, E, f)))
                            continue
                        val, z = (p, b) if p is not None else (q, a)
                        changed = OR(changed, put(z, val, f))

    def eqsym(y, z, vals=tuple(START)):
        return w.any(AND(sym[y].get(v, 0), sym[z].get(v, 0)) for v in vals)

    def reach(init, edge):
        """least fixpoint: r[z] = init[z] or some channel's y with r[y] and edge(ch, y, z)"""
        r = dict(init)
        more = True
        while more:
            more = False
            for ch in c.order:
                for y, z in (ch, ch[::-1]):
                    if not r.get(y):
                        continue
                    e = AND(r[y], NOT(r.get(z, 0)))
                    if not e:
                        continue
                    e = AND(e, edge(ch, y, z))
                    if e:
                        r[z] = OR(r.get(z, 0), e)
                        more = True
        return r

    def good():
        have = {}
        for kind in ('n', 'p'):
            init = {k: 1 for k in clocks}
            r = reach(init, lambda ch, y, z: 0 if z in clocks else AND(eqsym(y, z), chan_in(ch, ('on', kind))))
            have[kind] = {x: r.get(x, 0) for x in c.nodes}
        return have

    def lack(x, have, kind):
        """the words in which x's symbol needs kind and has no such drive"""
        return AND(w.where(sym[x], lambda s: s in NEED and kind in NEED[s]), NOT(have[kind][x]))

    def soft_levels(active):
        have = good()
        hits = []
        for x in c.nodes:
            for s, kind, a in (('v', 'n', 1), ('^', 'p', 0)):
                f = w.all((active, sym[x].get(s, 0), NOT(have[kind][x]), A[x].get(a, 0)))
                if f:
                    hits.append((x, f))
                    report(f, 'weak drive', f'{x}: soft level onto the other: at {a}, given {s} without '
                           f'{"an nFET" if kind == "n" else "a pFET"} path', (x,) + tuple(g for ch in c.touch[x] for _, g, _ in c.chans[ch]))
        any_ = 0
        if not quiet:
            for x, f in hits:
                w.move(sym[x], f, E)
                any_ = OR(any_, f)
        return any_

    def weak():
        have = good()
        for x in c.nodes:
            ln, lp = lack(x, have, 'n'), lack(x, have, 'p')
            if not (ln or lp):
                continue
            gates = (x,) + tuple(g for ch in c.touch[x] for _, g, _ in c.chans[ch])
            for miss, f in ((['n'], AND(ln, NOT(lp))), (['p'], AND(lp, NOT(ln))), (['n', 'p'], AND(ln, lp))):
                if not f:
                    continue
                via = ' or '.join(KIND[k] for k in miss)
                for g, s, a in w.cases(f, sym[x], A[x]):
                    if s in RAMPS:
                        report(g, 'weak drive', f'{x}: late ramp: {s} reaches it with no {via} path', gates)
                    elif a == START[s]:
                        report(g, 'weak drive', f'{x}: soft hold: at {a}, with no {via} path', gates)

    def relabel():
        init = {k: w.where(sym[k], lambda s: s in RAMPS) for k in clocks}
        ok = reach(init, lambda ch, y, z: 0 if z in clocks else
                   w.all((eqsym(y, z, RAMPS), chan_in(ch, ('on', 'n', 'p')), NOT(strands(ch)))))
        lost = {}
        for x in c.nodes:
            f = AND(w.where(sym[x], lambda s: s in RAMPS), NOT(ok.get(x, 0)))
            if f:
                lost[x] = f
                devs = [(nm, AND(device(kind, g).get('on', 0), opening(kind, g))) for ch in c.touch[x] for kind, g, nm in c.chans[ch]]
                names = sorted({nm for nm, _ in devs})
                flag = {nm: w.any(h for n2, h in devs if n2 == nm) for nm in names}
                parts = [{True: flag[nm], False: NOT(flag[nm])} for nm in names]
                for g, s, *bits in w.cases(f, sym[x], *parts):
                    via = [nm for nm, bt in zip(names, bits) if bt]
                    report(g, 'stranded', f'{x}: its {s} is carried only by transistors that turn off in the tick ({", ".join(via)})',
                           (x,) + tuple(gg for ch in c.touch[x] for _, gg, _ in c.chans[ch]))
        for x, f in lost.items():
            w.move(sym[x], f, S)

    def spread(active):
        changed = active
        while changed:
            act, changed = changed, 0
            for ch in c.order:
                for f1, k in w.cases(act, channel(ch)):
                    if k in ('off', 'amb'):
                        continue
                    for y, z in (ch, ch[::-1]):
                        for f, s1, v in w.cases(f1, sym[y], sym[z]):
                            if s1 is None or v == S or v == E:
                                continue
                            if v is not None:
                                if s1 == S:
                                    report(f, 'stranded meets drive', f'{z} ({v}) and stranded {y}', (z, y), True)
                                    guessed[z] = OR(guessed[z], f)
                                continue
                            if s1 == S or (k == 'maybe' and s1 in RAMPS):
                                if s1 in RAMPS:
                                    report(f, 'stranded', f'{z}: reached by {s1} from {y} through a transistor whose gate is stranded',
                                           (z, y) + tuple(g for _, g, _ in c.chans[ch]))
                                changed = OR(changed, put(z, S, f))
                            elif k == 'maybe' and s1 in START:
                                for g, a in w.cases(f, A[z]):
                                    if a in (0, 1, G) and a != START[s1]:
                                        report(g, 'charge sharing', f'{z} ({a}) and {y} ({s1}) through a transistor whose gate is stranded',
                                               (z, y) + tuple(gg for _, gg, _ in c.chans[ch]))
                                        changed = OR(changed, put(z, S, g))

    active = 1                                                          # the fill and cleanup
    while active:
        drive(active)
        r = soft_levels(active)
        a2 = AND(active, NOT(r))
        grew = 0
        for ch in c.order:
            a, b = ch
            if not a2:
                break
            base = w.all((a2, sym[a].get(None, 0), sym[b].get(None, 0)))
            if not base:
                continue
            for f, pa, pb in w.cases(base, A[a], A[b]):
                if (pa is None) == (pb is None):
                    continue
                z, o, ao = (a, b, pb) if pa is None else (b, a, pa)
                if ao not in (0, 1):
                    continue
                for g, k in w.cases(f, channel(ch)):
                    if k == 'on' or (k in WELL and START[WELL[k]] == ao):
                        w.move(A[z], g, ao)
                        grew = OR(grew, g)
        a3 = AND(a2, NOT(grew))
        hit = collections.defaultdict(int)
        for ch in c.order:
            a, b = ch
            if not a3:
                break
            base = w.all((a3, sym[a].get(None, 0), sym[b].get(None, 0)))
            if not base:
                continue
            for f, pa, pb, k in w.cases(base, A[a], A[b], channel(ch)):
                if pa is None or pb is None or pa == pb:
                    continue
                if k == 'off' or (k == 'maybe' or G in (pa, pb)) and not (k == 'amb' or E in (pa, pb)):
                    continue
                hit[a], hit[b] = OR(hit[a], f), OR(hit[b], f)
                if pa != E and pb != E and k != 'amb':
                    report(f, 'charge sharing', f'{a} ({pa}) and {b} ({pb})', (a, b) + tuple(g for _, g, _ in c.chans[ch]))
        anyhit = w.any(hit.values())
        stop = a3 if quiet else AND(a3, NOT(anyhit))
        if not quiet:
            for z, f in hit.items():
                w.move(sym[z], f, E)
        active = AND(active, NOT(stop))
    weak()
    relabel()
    active = 1                                                          # stranded charge
    while active:
        spread(active)
        hit = collections.defaultdict(int)
        for ch in c.order:
            a, b = ch
            base = w.all((active, sym[a].get(None, 0), sym[b].get(None, 0)))
            if not base:
                continue
            for f, pa, pb, k in w.cases(base, A[a], A[b], channel(ch)):
                if pa is None or pb is None or pa == pb or k in ('off', 'amb') or E in (pa, pb):
                    continue
                hit[a], hit[b] = OR(hit[a], f), OR(hit[b], f)
                report(f, 'charge sharing', f'{a} ({pa}) and {b} ({pb}): stranded', (a, b) + tuple(g for _, g, _ in c.chans[ch]))
        anyhit = w.any(hit.values())
        for z, f in hit.items():
            w.move(sym[z], f, S)
        active = AND(active, anyhit)

    if not quiet:                                                       # checks
        for ch in c.order:
            a, b = ch
            live = AND(chan_in(ch, ('on', 'n', 'p')), w.any(w.where(sym[x], lambda s: s in RAMPS or s == S) for x in ch))
            if not live:
                continue
            for kind, g, name in c.chans[ch]:
                f = w.all((live, w.where(sym[g], lambda s: s in RAMPS), device(kind, g).get('on', 0)))
                if not f:
                    continue
                op = opening(kind, g)
                report(AND(f, op), 'switching under current', f'{name} turns off (gate {g}) while {a} - {b} carries a ramp', (g, a, b))
                report(AND(f, NOT(op)), 'switching under current', f'{name} turns on (gate {g}) while {a} - {b} carries a ramp', (g, a, b))
        for x in c.nodes:
            for f, s, a in w.cases(1, sym[x], A[x]):
                if s in START and a in (0, 1) and START[s] != a:
                    report(f, 'jump', f'{x}: at {a}, given {s}', (x,))
                elif s in START and a == G:
                    report(f, 'jump', f'{x}: stranded, then given {s}', (x,))

    for r in c.rules:                                                   # rule modules
        if hasattr(r, 'check_words'):
            r.check_words(c, t, sym, A, report, quiet)

    # Taint (walk.py): the least set of clean nodes
    def vouched(kind, g):
        want = 1 if kind == 'n' else 0
        return OR(clean.get(g, 0), AND(A0[g].get(want, 0), NOT(T0[g])) if g in A0 else 0)

    def taint_edge(ch, y, z):
        if z in clocks:
            return 0
        a, b = ch
        f = chan_in(ch, ('on', 'n', 'p'))
        if not f:
            return 0
        ons = [(device(kind, g).get('on', 0), kind, g) for kind, g, _ in c.chans[ch]]
        f = AND(f, NOT(w.any(AND(o, NOT(vouched(kind, g))) for o, kind, g in ons)))
        ramp = w.any(w.where(sym[x], lambda s: s in RAMPS) for x in ch)
        f = AND(f, NOT(AND(ramp, w.any(AND(o, w.where(sym[g], lambda s: s in RAMPS)) for o, _, g in ons))))
        return w.all((f, NOT(guessed[z]), w.where(sym[z], lambda s: s in START), eqsym(y, z)))

    clean = {k: 1 for k in clocks}
    for x in c.nodes:
        clean[x] = AND(AND(sym[x].get(None, 0), w.where(A[x], lambda a: a in (0, 1, None))), NOT(T0[x]))
    while True:                                 # gates vouch through clean, so iterate reach until clean stops growing
        new = reach(clean, taint_edge)
        if all(new.get(x, 0) == clean.get(x, 0) for x in new):
            break
        clean = new
    for x in c.nodes:
        T[x] = NOT(clean.get(x, 0))
    for kind, text, nodes, follow, cond in pend:
        k = (kind, text)
        f = AND(cond, NOT(seen.get(k, 0)))
        if not f:
            continue
        seen[k] = OR(seen.get(k, 0), f)
        bad = w.any(OR(T0.get(n, 0), w.where(A0[n], lambda a: a in (E, G)) if n in A0 else 0) for n in nodes)
        root = 0 if follow else AND(f, NOT(bad))
        errors.append((period, t, kind, text, f, root, W.severity(c, kind, nodes)))

    init = {k: w.where(c.raw[k][t], lambda s: s in '/\\^v') for k in clocks}   # drawing: from a strongly driven clock
    drv = reach(init, lambda ch, y, z: 0 if z in clocks else
                w.any(AND(AND(sym[y].get(v, 0), sym[z].get(v, 0)),
                          OR(chan_in(ch, ('on',)), chan_in(ch, (('n',) if v == 'v' else ('p',) if v == '^' else ()))))
                      for v in START))

    for x in c.nodes:
        newA, d, h = {}, {}, 0
        for f, s, a in w.cases(1, sym[x], A[x]):
            for g in (f,):
                if s == E:
                    na, dd, hh = E, E, 0
                elif s == S:
                    na, dd, hh = G, S, 1
                elif s is None:
                    na, dd, hh = a, {E: E, G: S, None: '?', 1: '-', 0: '_'}[a], 1
                else:
                    na, hh = END[s], 0
                    if s in RAMPS:
                        dd = s
                        newA[na] = OR(newA.get(na, 0), g)
                        d[dd] = OR(d.get(dd, 0), g)
                        continue
                    dx = AND(g, drv.get(x, 0))
                    if dx:
                        d[s] = OR(d.get(s, 0), dx)
                    rest = AND(g, NOT(drv.get(x, 0)))
                    if rest:
                        d['-' if END[s] else '_'] = OR(d.get('-' if END[s] else '_', 0), rest)
                    newA[na] = OR(newA.get(na, 0), g)
                    continue
                newA[na] = OR(newA.get(na, 0), g)
                d[dd] = OR(d.get(dd, 0), g)
                if hh:
                    h = OR(h, g)
        for r in c.rules:                       # a rule module sets the node's level at the end of the tick
            if hasattr(r, 'settle_words'):
                for lv, g in r.settle_words(c, t, x, sym[x]):
                    if g:
                        w.move(newA, g, lv)
                        w.move(d, g, '-' if lv else '_')
                        T[x] = AND(T[x], NOT(g))
        A[x] = newA
        if not quiet:
            pic[x].append(d)
            held[x].append(h)


# ---------------------------------------------------------------------------------------------------------------- words

def from_words(words: Sequence[dict], names: Optional[Sequence[str]] = None):
    """A SymCircuit from concrete words, each {clocks, devs, seed}, indexed by binary variables (w0 = least significant).
    Words beyond the list's length repeat the last. Devices must agree."""
    k = max(1, (len(words) - 1).bit_length())
    names = list(names or [f'w{i}' for i in range(k)])
    m = Manager(names)
    wd = Words(m)
    d0 = words[0]
    for d in words[1:]:
        if sorted(d['devs']) != sorted(d0['devs']):
            raise ValueError('words differ in devices')

    def minterms(i):
        last = i == len(words) - 1
        f = 0
        for j in range(1 << k):
            if j == i or (last and j >= len(words)):
                f = wd.OR(f, wd.all(m.var(names[b]) if j >> b & 1 else wd.NOT(m.var(names[b])) for b in range(k)))
        return f
    sel = [minterms(i) for i in range(len(words))]
    clocks = {}
    for x in d0['clocks']:
        n = len(d0['clocks'][x])
        clocks[x] = []
        for t in range(n):
            p = {}
            for i, d in enumerate(words):
                s = d['clocks'][x][t]
                p[s] = wd.OR(p.get(s, 0), sel[i])
            clocks[x].append(p)
    seed = {}
    nets = set(d0['clocks']) | {n for dv in d0['devs'] for n in dv[2:]}
    for x in nets:
        p = {}
        for i, d in enumerate(words):
            v = d['seed'].get(x)
            p[v] = wd.OR(p.get(v, 0), sel[i])
        seed[x] = p
    return SymCircuit(m, clocks, d0['devs'], seed), sel, names


def check(words: Sequence[dict], periods: int, warm: int = 0, verbose: bool = True):
    """The symbolic walk against walk.walk on each word: the same errors (period, tick, kind, text, root, severity) and the
    same drawn symbols. Returns the number of differences."""
    import time
    t0 = time.time()
    sc, sel, names = from_words(words)
    pic, held, errs = walk(sc, periods, warm)
    ts = time.time() - t0
    m = sc.w.m
    bad = 0
    t1 = time.time()
    for i, d in enumerate(words):
        bits = m.one(sel[i])
        bits = {n: bits.get(n, 0) for n in names}
        cc = W.Circuit(d['clocks'], d['devs'], d['seed'])
        cpic, cheld, cerr, _ = W.walk(cc, periods, warm)
        want = collections.Counter((p, t, k, tx, bool(r), sv) for p, t, k, tx, r, sv in cerr)
        got = collections.Counter((p, t, k, tx, bool(m.value(r, bits)), sv) for p, t, k, tx, f, r, sv in errs if m.value(f, bits))
        if want != got:
            bad += 1
            if verbose:
                print(f'  word {i}: errors differ: only concrete {sorted(want - got)[:4]}, only symbolic {sorted(got - want)[:4]}')
        for x in cc.nodes:
            sp = ''.join(next(v for v, f in p.items() if m.value(f, bits)) for p in pic[x])
            sh = ''.join('1' if m.value(f, bits) else '0' for f in held[x])
            if sp != cpic[x] or sh != cheld[x]:
                bad += 1
                if verbose:
                    print(f'  word {i}: {x}: concrete {cpic[x]} {cheld[x]}, symbolic {sp} {sh}')
                break
    if verbose:
        print(f'  {len(words)} words: symbolic {ts:.1f} s ({m.size()} BDD nodes), concrete {time.time() - t1:.1f} s, '
              f'{len(errs)} error records, {bad} differences')
    return bad

