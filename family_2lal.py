"""family_2lal.py -- the 2LAL family module: dual-rail 2LAL and 4LAL (quad-rail 2LAL).

What the walker needs to know about a family, beyond its transistors:
  lines(deck)                 the logical lines: a dual-rail line x is the nets xt and xc (C the voltage complement of T);
                              a 4LAL line also has its negation line nx (nxt, nxc), so that exactly one of x and nx pulses
                              when the line carries data, and neither when it rests
  variables(deck, spec)       the free variables of a symbolic walk and the starting values (seed partitions) they give
  pulses(...)                 each line's values, pulse by pulse, as functions of the variables

Variables. `auto` gives a variable to every line that carries data at the start (a 4LAL line: exactly one of xt and nxt
starts high; a dual-rail line: exactly one of xt and xc), each stage its own (d2 and d3 in x9.xutcola: variables xutcola.d2, xutcola.d3); the walk then finds how they must
relate (d3 = d2 through a buffer, other functions through a cell). `stems` gives one variable to the stages of a line that
share a name stem in one subcircuit instance, which is right only where buffers join them. An explicit spec names the lines:
NAME=LINE[,LINE...], with LINE the net name without its rail letter (x9.xutcola.d2); a dual-rail line takes xt = NAME,
xc = ~NAME, a 4LAL line also nxt = ~NAME, nxc = NAME.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import collections
import re
from typing import Dict, List, Optional, Tuple

NAME = '2lal'


class Line:
    def __init__(self, base, t, c, nt=None, nc=None):
        self.base, self.t, self.c, self.nt, self.nc = base, t, c, nt, nc

    @property
    def quad(self):
        return self.nt is not None

    def __repr__(self):
        return f'Line({self.base}{", 4LAL" if self.quad else ""})'


def _split(base):
    return base.rsplit('.', 1) if '.' in base else ('', base)


def _neg(base):
    par, last = _split(base)
    return f'{par}.n{last}' if par else f'n{last}'


def lines(deck) -> Dict[str, Line]:
    """the dual-rail lines of the deck's transistor nets, those with a negation line as 4LAL lines (keyed by base name)"""
    nets = {n for d in deck.devices for n in d[2:]} | set(deck.seed)
    pairs = {x[:-1] for x in nets if x.endswith('t') and x[:-1] + 'c' in nets and x not in deck.clocks}
    out = {}
    for b in sorted(pairs):
        par, last = _split(b)
        if last.startswith('n') and (f'{par}.{last[1:]}' if par else last[1:]) in pairs:
            continue                                    # the negation line of another line
        nb = _neg(b)
        if nb in pairs:
            out[b] = Line(b, b + 't', b + 'c', nb + 't', nb + 'c')
        else:
            out[b] = Line(b, b + 't', b + 'c')
    return out


def detect(deck) -> bool:
    """most transistor nets belong to dual-rail lines"""
    ls = lines(deck)
    rails = {n for ln in ls.values() for n in (ln.t, ln.c, ln.nt, ln.nc) if n}
    nets = {n for d in deck.devices for n in d[2:]} - set(deck.clocks)
    return bool(nets) and len(rails & nets) >= 0.5 * len(nets)


def variables(deck, spec='auto') -> Tuple[List[Tuple[str, List[str]]], Dict[str, Line]]:
    """[(variable, [line base, ...])] for a spec: 'auto', 'none', or a list of NAME=LINE[,LINE...]"""
    ls = lines(deck)
    if spec in (None, 'none', ()):
        return [], ls
    if spec in ('auto', 'stems'):
        groups = collections.defaultdict(list)
        for b, ln in ls.items():
            if (deck.seed.get(ln.t, 0) + deck.seed.get(ln.nt, 0) == 1 if ln.quad
                    else deck.seed.get(ln.t, 0) + deck.seed.get(ln.c, 0) == 1):
                par, last = _split(b)
                groups[(par, re.sub(r'\d+$', '', last) if spec == 'stems' else last)].append(b)
        out, used = [], set()
        for (par, stem), bs in sorted(groups.items()):
            parts = par.split('.') if par else []
            k = 1
            name = '.'.join(parts[-k:] + [stem]) if parts else stem
            while name in used and k < len(parts):
                k += 1
                name = '.'.join(parts[-k:] + [stem])
            used.add(name)
            out.append((name, sorted(bs)))
        return out, ls
    out = []
    for item in spec:
        name, _, nets = item.partition('=')
        bs = [n.strip().lower() for n in nets.split(',') if n.strip()]
        for b in bs:
            if b not in ls:
                raise ValueError(f'{b}: not a line of this deck (give the net name without its rail letter t or c)')
        out.append((name.strip(), bs))
    return out, ls


def solve_order(groups) -> List[str]:
    """the order in which to express variables through the others: lines inside cells before the lines between them (the
    deeper in the hierarchy, the earlier), and among those the latest pipeline stage first (a line's stage is the number its
    name ends in), so that a3 = a2 ^ r2 rather than r2 = a2 ^ a3"""
    def key(item):
        line = item[1][0]
        m = re.search(r'(\d+)$', line)
        return line.count('.'), int(m.group(1)) if m else -1
    return [name for name, _ in sorted(reversed(groups), key=key, reverse=True)]


def seed_partitions(deck, m, groups, ls) -> Dict[str, dict]:
    """the starting values as partitions: fixed nets {value: 1}, the free lines' rails functions of their variables"""
    seed = {x: {v: 1} for x, v in deck.seed.items()}
    for name, bs in groups:
        v = m.add(name)
        nv = m.not_(v)
        for b in bs:
            ln = ls[b]
            seed[ln.t], seed[ln.c] = {1: v, 0: nv}, {0: v, 1: nv}
            if ln.quad:
                seed[ln.nt], seed[ln.nc] = {0: v, 1: nv}, {1: v, 0: nv}
    return {x: {k: f for k, f in p.items() if f} for x, p in seed.items()}


def pulses(m, words, pic, ln: Line, care: int = 1) -> List[Tuple[int, int, int]]:
    """[(tick, value, faulty)] for each tick in which the line holds a pulse (its T rail flat high in some word): value the
    words in which it is high; faulty the words in which a 4LAL line is not one-hot then (both or neither of x, nx high).
    Only the words of `care` count."""
    out = []
    hi = lambda p: words.any(f for s, f in p.items() if s in ('^', '-'))
    for t, p in enumerate(pic[ln.t]):
        h = hi(p)
        hn = hi(pic[ln.nt][t]) if ln.quad else None
        if not m.and_(m.or_(h, hn or 0), care):
            continue
        bad = m.not_(m.xor(h, hn)) if ln.quad else 0
        out.append((t, h, bad))
    return out


# --------------------------------------------------------------------------------------------- a subcircuit walked alone
#
# A subcircuit (IP) is walked by itself in an environment (Frank's empty register stages, as far as needed):
#   * its clock ports get the four phases, the first rising at tick 0; nsub is GND, psub is Vp;
#   * a source sets each input line in every group of four ticks (rise and plateau, from the input's tick) with that group's
#     variable, then lets go: returning the input to rest is the cell's job (else "input not returned to rest"). A line the
#     cell only reads (carried: returned to rest by a neighbor) is driven through its whole pulse;
#   * each output line feeds an empty register stage built as 2L.cir's PHAS2 (forward t-gates set a copy z from the next
#     phase, gated by the output; reverse t-gates, gated by z, return the output to rest), and z is returned to rest ideally.
#
# Which ports are what: a `* walker:` comment line in the deck (or a side file) first, else 4L.cir's convention.

PHASES = '/^\\v'                                # a clock that rises at tick 0
REST_T, REST_C = 'v', '^'


class Skip(Exception):
    """a subcircuit that is not walked, with the reason"""


def decls(text_lines) -> Dict[str, Dict[str, str]]:
    """`* walker: [NAME] key=value ...` lines: {'' (the whole file) or subcircuit name: {key: value}}"""
    out: Dict[str, Dict[str, str]] = {}
    for line in text_lines:
        m = re.match(r'\s*\*\s*walker:\s*(.*)', line, re.I)
        if not m:
            continue
        toks = m.group(1).split()
        name = ''
        if toks and '=' not in toks[0]:
            name, toks = toks[0].lower(), toks[1:]
        d = out.setdefault(name, {})
        for t in toks:
            k, _, v = t.partition('=')
            d[k.lower()] = v
    return out


class Port:
    def __init__(self, name, line, tick, carried=False):
        self.name, self.line, self.tick, self.carried = name, line, tick, carried

    def rails(self):
        ln = self.line
        return [r for r in (ln.t, ln.c, ln.nt, ln.nc) if r]


class Interface:
    def __init__(self):
        self.inputs: List[Port] = []            # the box's inputs, at tick 0 unless declared otherwise
        self.outputs: List[Port] = []           # the box's outputs
        self.clocks: List[str] = []
        self.rails: Dict[str, int] = {}
        self.convention = ''
        self.shift = 0                          # the cell's L0 rises at this tick of the box
        self.devices: List[tuple] = []          # the box's empty registers
        self.added = 0                          # how many
        self.setup: List[str] = []              # the cell's ports one or more phases before its inputs
        self.hold: List[str] = []               # and after its outputs


def _ticked(text):
    """'ar@0,ac@1,br' -> [(name, tick or None)]"""
    out = []
    for item in text.split(','):
        item = item.strip().lower()
        if item:
            n, _, t = item.partition('@')
            out.append((n, int(t) if t else None))
    return out


ROLE_TICK = {'p': -1, 'i': 0, 'o': 1, 'q': 2}       # 4L.cir: setup copy, input, output, hold copy


def interface(ports: Sequence[str], d: Dict[str, str]) -> Interface:
    """the cell's interface from its ports and its declaration d (empty: 4L.cir's convention).

    A cell's lines form chains, one per signal: the ports that carry it, each at its tick (the cell's L0 rising at tick 0),
    each read by the cell or driven by it. 4L.cir's convention: x's ports xi (input, tick 0) and xo (output, tick 1), and
    for setup and hold xp (one phase before xi) and xq (xo one phase later), as in its DATASHEET. A declaration gives the
    chains itself: chains=ar@0,ac@1>/br@0>/yo@1 outputs=yo (`/` between chains, `>`: the signal goes on past the cell).
    The cell is then walked in its bounding box: empty registers (2L.cir's PHAS2 per rail pair) carry each signal from the
    box's first tick to where the cell needs it, between ports the cell does not join itself, and on to the box's last tick."""
    ps = [p.lower() for p in ports]
    pset = set(ps)
    io = Interface()
    io.convention = 'declared' if d else "4L.cir's"
    io.clocks = ([c.strip().lower() for c in d['clocks'].split(',')] if 'clocks' in d
                 else [f'l{k}' for k in range(4)])
    if len(io.clocks) != 4 or not set(io.clocks) <= pset:
        raise Skip('no clock ports L0-L3 (declare clocks=)')
    for item in (d.get('rails') or 'nsub:0,psub:1').split(','):
        n, _, v = item.partition(':')
        if n.strip().lower() in pset:
            io.rails[n.strip().lower()] = int(v)
    bases = [p[:-1] for p in ps if p.endswith('t') and p[:-1] + 'c' in pset]
    neg = d.get('negation', 'prefix:n')
    pairs = {}
    if neg.startswith('pair:'):
        for item in neg[5:].split(','):
            a, _, b = item.partition('/')
            pairs[a.strip().lower()] = b.strip().lower()
    else:
        pre = neg.partition(':')[2] or 'n'
        for b in bases:
            if pre + b in bases:
                pairs[b] = pre + b
    negs = set(pairs.values())

    def line(b):
        nb = pairs.get(b)
        return Line(b, b + 't', b + 'c', nb + 't' if nb else None, nb + 'c' if nb else None)

    # chains: [([(base, tick, driven by the cell)], goes on past the cell)]
    chains = []
    if 'chains' in d:
        outs = {x for x, _ in _ticked(d.get('outputs', ''))}
        for item in d['chains'].split('/'):
            on = item.endswith('>')
            ch = [(b, 0 if t is None else t, b in outs) for b, t in _ticked(item.rstrip('>'))]
            chains.append((ch, on or ch[-1][2]))
    elif 'inputs' in d or 'outputs' in d:
        chains += [([(b, 0 if t is None else t, False)], False) for b, t in _ticked(d.get('inputs', ''))]
        chains += [([(b, 1 if t is None else t, True)], True) for b, t in _ticked(d.get('outputs', ''))]
    else:
        roles = dict(ROLE_TICK)                         # roles=i:0,o:4,q:5 moves the roles' ticks
        for item in (d.get('roles') or '').split(','):
            if ':' in item:
                k, _, v = item.partition(':')
                roles[k.strip().lower()] = int(v)
        stems = collections.OrderedDict()
        for b in bases:
            if b not in negs and b[-1:] in roles and not (d.get('internal') and re.fullmatch(d['internal'], b, re.I)):
                stems.setdefault(b[:-1], []).append(b)
        for stem, bs in stems.items():
            ch = sorted(((b, roles[b[-1]], b[-1] == 'o') for b in bs), key=lambda x: x[1])
            chains.append((ch, ch[-1][2] or ch[-1][0][-1] == 'q'))
    for ch, _ in chains:
        for b, _, _ in ch:
            if b not in bases:
                raise Skip(f'{b}: no ports {b}T and {b}C')
    used = set(io.clocks) | set(io.rails) | {r for ch, _ in chains for b, _, _ in ch for r in (b + 't', b + 'c')}
    if d.get('internal'):                               # ports that are the cell's own nodes, brought out (internal=m.*)
        rx = re.compile(d['internal'], re.I)
        used |= {p for p in ps if rx.fullmatch(p[:-1] if p[-1:] in 'tc' else p)}
    used |= {r for ch, _ in chains for b, _, _ in ch if b in pairs for r in (pairs[b] + 't', pairs[b] + 'c')}
    left = [p for p in ps if p not in used]
    if left:
        named = []
        for x in left:
            b = x[:-1] if x[-1:] in 'tc' and x[:-1] in bases else x
            b = next((a for a, nb in pairs.items() if nb == b), b)
            if b not in named:
                named.append(b)
        why = ("none of 4L.cir's roles (..i, ..o, ..p, ..q)" if not d else 'not declared')
        raise Skip(f'{"lines" if all(b in bases for b in named) else "ports"} {", ".join(named)}: {why}; '
                   'declare them with a `* walker:` line')
    # the bounding box
    lo = min(t for ch, _ in chains for _, t, _ in ch)
    io.shift = S = -lo
    E = max(t for ch, _ in chains for _, t, _ in ch) + S
    clk = lambda j: io.clocks[(j - S) % 4]           # the clock net that rises at tick j of the box (mod 4)
    taken = set(bases) | {nb for nb in pairs.values()}

    def fresh(stem, t):
        k = 0
        while True:
            b = f'box.{stem}{t}' + (f'_{k}' if k else '')
            if b not in taken:
                taken.add(b)
                par, last = _split(b)
                return Line(b, b + 't', b + 'c', f'{par}.n{last}t', f'{par}.n{last}c')

    def reg(src: Line, dst: Line, j: int):
        """an empty register from src (at tick j) to dst (j + 1): 2L.cir's PHAS2 for each rail pair"""
        io.added += 1
        for (st, sc), (dt, dc) in (((src.t, src.c), (dst.t, dst.c)), ((src.nt, src.nc), (dst.nt, dst.nc))):
            if not st or not dt:
                continue
            io.devices += [(f'box.{dt}.fn', 'n', st, dt, clk(j + 1)), (f'box.{dt}.fp', 'p', sc, dt, clk(j + 1)),
                           (f'box.{dc}.fn', 'n', st, dc, clk(j + 3)), (f'box.{dc}.fp', 'p', sc, dc, clk(j + 3)),
                           (f'box.{st}.rn', 'n', dt, st, clk(j)), (f'box.{st}.rp', 'p', dc, st, clk(j)),
                           (f'box.{sc}.rn', 'n', dt, sc, clk(j + 2)), (f'box.{sc}.rp', 'p', dc, sc, clk(j + 2))]
    names = set()

    def name(b):
        n = b
        while n in names:
            n += "'"
        names.add(n)
        return n
    for ch, goes_on in chains:
        nodes = [(line(b), t + S, drv) for b, t, drv in ch]
        stem = ch[0][0]
        if nodes[0][2] is False:                     # the signal enters the box at tick 0
            first, t0, _ = nodes[0]
            while t0 > 0:
                prev = fresh(stem, t0 - 1)
                reg(prev, first, t0 - 1)
                first, t0 = prev, t0 - 1
            inp = next((b for b, _, _ in ch if b.endswith('i')), ch[0][0])
            io.inputs.append(Port(name(inp), first, 0))
        for (a, ta, _), (b, tb, drv) in zip(nodes, nodes[1:]):
            if drv:
                continue                             # the cell makes b
            cur = a
            for j in range(ta, tb):
                nxt = b if j + 1 == tb else fresh(stem, j + 1)
                reg(cur, nxt, j)
                cur = nxt
        if goes_on:
            last, tl, _ = nodes[-1]
            while tl < E:
                nxt = fresh(stem, tl + 1)
                reg(last, nxt, tl)
                last, tl = nxt, tl + 1
            out = next((b for b, _, drv in ch if drv), ch[-1][0])
            io.outputs.append(Port(name(out), last, E))
        io.setup += [b for b, t, _ in ch if t < 0]
        io.hold += [b for b, t, drv in ch if not drv and t > 0 and any(d_ for _, _, d_ in ch)]
    if not io.inputs or not io.outputs:
        raise Skip('no inputs or no outputs')
    return io


def var(name, g):
    return name if g == 0 else f'{name}{{{g}}}'


class _Env:
    """the rule module of the environment: inputs must be back at rest when their fall ends; z is returned to rest"""

    def __init__(self, checks, resets):
        self.checks = checks                    # {tick: [(rail, rest level)]}: at the start of tick, the rail must be at rest
        self.resets = resets                    # {(tick, net): level}: at the end of tick, net is set to level

    def check_words(self, c, t, sym, A, report, quiet):
        w = c.w
        for rail, rest in self.checks.get(t, ()):
            bad = w.where(A[rail], lambda a: a != rest)
            if bad:
                report(bad, 'input not returned to rest', f'{rail}: not at rest after its fall', (rail,))

    def settle_words(self, c, t, x, sym_x):
        lv = self.resets.get((t, x))
        return [] if lv is None else [(lv, 1)]


def environment(m, io: Interface, groups: int, stage: bool = True, words: Optional[int] = None):
    """the environment of a cell walked alone, over `groups` groups of four ticks: (clocks, devices, seed, hold, rules,
    variables [[name per input, group 0], [group 1], ...]). Variables are added to m group by group."""
    n = 4 * groups
    clocks: Dict[str, List[dict]] = {}
    for k, c in enumerate(io.clocks):
        clocks[c] = [{PHASES[(t - k - io.shift) % 4]: 1} for t in range(n)]
    for r, lv in io.rails.items():
        clocks[r] = [{'^' if lv else 'v': 1} for _ in range(n)]
    words = groups if words is None else min(words, groups)  # the groups whose inputs are variables; later ones carry 0
    names = [[var(p.name, g) for p in io.inputs] for g in range(words)]
    vs = [[m.add(x) for x in row] for row in names]
    devices, seed, hold, checks, resets = list(io.devices), {}, [], {}, {}
    for j, p in enumerate(io.inputs):
        s = p.tick
        for rail, is_c, neg in ((p.line.t, 0, 0), (p.line.c, 1, 0), (p.line.nt, 0, 1), (p.line.nc, 1, 1)):
            if not rail:
                continue
            src = 'env.src.' + rail
            seq = []
            for t in range(n):
                g, r = divmod(t - s, 4)
                rest = REST_C if is_c else REST_T
                if g < 0 or g >= groups:
                    seq.append({rest: 1})
                    continue
                v = vs[g][j] if g < words else 0
                on = m.not_(v) if neg else v
                sym = PHASES[r]
                if is_c:
                    sym = {'/': '\\', '\\': '/', '^': 'v', 'v': '^'}[sym]
                if not p.carried and r == 3:
                    sym = rest
                part = {sym: on, rest: m.not_(on)} if sym != rest else {rest: 1}
                seq.append({k: f for k, f in part.items() if f})
            if p.carried:
                clocks[src] = seq
                devices += [(src + '.n', 'n', 'env.on', rail, src), (src + '.p', 'p', 'env.off', rail, src)]
            else:
                clocks[src] = seq
                en, enb = f'env.en{s % 4}', f'env.enb{s % 4}'
                devices += [(src + '.n', 'n', en, rail, src), (src + '.p', 'p', enb, rail, src)]
                for g in range(groups):
                    t3 = 4 * g + s + 3
                    if t3 < n:
                        checks.setdefault(t3, []).append((rail, 1 if is_c else 0))
            seed[rail] = 1 if is_c else 0
            hold.append((f'^{re.escape(rail)}$', None))
    for s in {p.tick % 4 for p in io.inputs if not p.carried}:
        clocks[f'env.en{s}'] = [{'^\\v/'[(t - s) % 4]: 1} for t in range(n)]
        clocks[f'env.enb{s}'] = [{'v/^\\'[(t - s) % 4]: 1} for t in range(n)]
    if any(p.carried for p in io.inputs):
        clocks['env.on'] = [{'^': 1} for _ in range(n)]
        clocks['env.off'] = [{'v': 1} for _ in range(n)]
    for p in io.outputs:
        for r in p.rails():
            seed[r] = 1 if r in (p.line.c, p.line.nc) else 0
        if not stage or p.tick is None:
            continue
        k = p.tick
        ck = lambda d: io.clocks[(k + d - io.shift) % 4]
        for t_, c_ in ((p.line.t, p.line.c), (p.line.nt, p.line.nc)):
            if not t_:
                continue
            zt, zc = f'env.z.{t_}', f'env.z.{c_}'
            devices += [(zt + '.fn', 'n', t_, zt, ck(1)), (zt + '.fp', 'p', c_, zt, ck(1)),
                        (zc + '.fn', 'n', t_, zc, ck(3)), (zc + '.fp', 'p', c_, zc, ck(3)),
                        (t_ + '.rn', 'n', zt, t_, ck(0)), (t_ + '.rp', 'p', zc, t_, ck(0)),
                        (c_ + '.rn', 'n', zt, c_, ck(2)), (c_ + '.rp', 'p', zc, c_, ck(2))]
            seed[zt], seed[zc] = 0, 1
            for t in range(n):
                if (t - (k + 1)) % 4 == 2 and t >= k + 3:
                    resets[(t, zt)], resets[(t, zc)] = 0, 1
    return clocks, devices, seed, hold, [_Env(checks, resets)], names
