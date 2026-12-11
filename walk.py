"""walk.py -- walk an adiabatic circuit, transistor by transistor, from its clocks' pictograms and its starting state.

The circuit:
  clocks   {net: pictogram}, one symbol per tick, every pictogram the same length (the period):
           /  rises      \\ falls      ^ v  driven high, low      - _  high, low, weakly driven
  devices  [(name, kind, gate, end1, end2)], kind 'n' or 'p'; the two ends are interchangeable
  seed     {net: 0 or 1}, from the deck's .ic lines; a node not in it is unknown until something reaches it
  rules    rule modules (see Rule): checks added by a circuit family

Values at a boundary: 0, 1, E (a logic fault: the level cannot be vouched for), G (stranded: charge left part way between the
rails by a switch that opened while it carried a ramp; drawn ~). In a tick a node has a symbol (/ \\ ^ v), ~ (stranded), E,
or none (undriven: tri-state, it holds its charge).

Rules, per tick:
  * A transistor conducts in a tick if its gate is at its on level (1 for n, 0 for p) at either end of the tick. A gate at
    G may conduct ("maybe").
  * The transistors across the same two nodes are one channel: on (both kinds conduct), n or p (one kind only), off,
    ambiguous (it depends on a gate in error), or maybe (it depends on a gate at G).
  * The fill. Every conducting channel copies a driven symbol from a clock onward to undriven nodes; two different driven
    symbols that meet are a conflict (both ends E); E spreads through every channel that conducts or may conduct. The fill
    only raises symbols, in the order none < ~ < a driven symbol < E, so its result does not depend on the visiting order.
  * Drive strength. Apart from the fill, a node has an n-drive if a path of channels with a conducting nFET reaches it from a
    clock with its symbol, and a p-drive likewise: kinds intersect along a path and add over parallel paths, so n-drive
    plus p-drive is strong and n-drive twice is still n-drive. A low level needs n, a high level p, a ramp both. Weak drive
    (one error, three symptoms, decided on the finished fill): a level without its kind onto a node at the other level
    ("soft level onto the other", E); a ramp without both ("late ramp", the node follows it a threshold late); a level
    without its kind on a node already at it ("soft hold": noise margin). Not modeled: a weak level on a gate.
  * Charge sharing: two undriven nodes at different levels joined by a conducting channel (both E).
  * Stranded charge. A ramp carried only by transistors whose gates ramp toward off reaches the far node as ~ ("stranded").
    ~ spreads through conducting channels to undriven nodes; clocks never take it. A driven symbol meeting ~ wins
    ("stranded meets drive"). A maybe channel passes ~ from a ramp or ~ ("stranded": the gate rule), harms nothing across
    equal flat ends, and shares charge across different levels (both ends ~). A G node given a driven symbol is a jump.
  * Checks: a jump (a node given a symbol that starts at the level it is not at), switching under current (a transistor
    whose gate ramps while its channel carries a ramp).
  * Floating (a warning). A node with a channel to a DC supply (a clock whose pictogram never changes) is clamped, unless
    every transistor of the channel is held off throughout (its gate a DC supply at its off level, as a reset transistor is
    after the reset). The circuit means a clamped node to be driven, so it may never be undriven. Every other node may
    float without limit, since how long a charge holds is a question of leakage and speed, not of logic. A deck's `* HOLD: regex=ticks|any` lines override this.
  * Bounded loss (a warning). A deck's `* LOSS: regex ...` lines name nodes where the designer accepts a loss, such as
    charge left between transistors in series and lost later; a report whose own nodes are all such nodes is a warning.
  * Root or follow-on. Each report is a root, or a follow-on of an earlier error: a node is tainted when its value rests on
    a recovery guess (E, ~, or a drive over stranded charge) or reaches it only through tainted or switching transistors.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import collections
import random
import re
from typing import Dict, List, Optional, Sequence, Tuple

START = {'/': 0, '\\': 1, '^': 1, 'v': 0}
END = {'/': 1, '\\': 0, '^': 1, 'v': 0}
FLAT = {'-': '^', '_': 'v'}
RAMPS = ('/', '\\')
WELL = {'n': 'v', 'p': '^'}          # the flat level each kind passes well
E = 'E'
G = 'G'                              # the stranded level, at a boundary
S = '~'                              # stranded, in a tick
WARN = {'floating'}                  # report kinds that are warnings (the intent rule), not errors


class Rule:
    """A rule module: a circuit family's own checks, called by the walker every tick (both hooks optional).
      check(c, t, sym, A, report, quiet)   after the fill and the walker's checks: sym {net: symbol}, A {node: level at the
                                           start of the tick}; report(kind, text, nodes) records an error
      settle(c, t, x, s) -> 0, 1 or None   at the end of the tick, for node x with symbol s (None: undriven): a level that
                                           the family sets by means outside the walker's view, or None"""


class Circuit:
    def __init__(self, clocks: Dict[str, str], devices: Sequence[Tuple[str, str, str, str, str]], seed: Dict[str, int],
                 hold: Optional[Sequence[Tuple[str, Optional[int]]]] = None, rules: Sequence['Rule'] = (),
                 loss: Optional[Sequence[str]] = None):
        periods = {len(w) for w in clocks.values()}
        if len(periods) != 1:
            raise ValueError(f'clock pictograms of different lengths: {sorted(periods)}')
        self.n = periods.pop()
        bad = {s for w in clocks.values() for s in w} - set('/\\^v-_')
        if bad:
            raise ValueError(f'unknown pictogram symbols {sorted(bad)}')
        self.raw = dict(clocks)
        self.clocks = {c: ''.join(FLAT.get(s, s) for s in w) for c, w in clocks.items()}
        chans: Dict[Tuple[str, str], List[Tuple[str, str, str]]] = {}
        for name, kind, g, a, b in devices:
            if kind not in ('n', 'p'):
                raise ValueError(f'{name}: kind {kind!r}')
            if a == b:
                continue                                        # a transistor shorted on itself joins nothing
            chans.setdefault(tuple(sorted((a, b))), []).append((kind, g, name))
        self.chans = chans
        self.order = list(chans)
        nets = {x for ch in chans for x in ch} | {g for devs in chans.values() for _, g, _ in devs}
        self.nodes = sorted(nets - set(clocks))
        self.seed = {x: seed[x] for x in self.nodes if x in seed}
        self.touch = collections.defaultdict(list)              # node -> its channels
        for ch in chans:
            for x in ch:
                self.touch[x].append(ch)
        # Floating: a node with a channel to a DC supply (a clock whose pictogram never changes) is clamped and may never be
        # undriven; every other node may float without limit. `hold` overrides, in order: (regex, ticks or None for any),
        # from the deck's `* HOLD: regex=ticks|any ...` lines (read_hold).
        const = {k for k, w in self.clocks.items() if len(set(w)) == 1}
        self.rules = list(rules)
        off = {'n': {k for k, w in self.clocks.items() if set(w) == {'v'}}, 'p': {k for k, w in self.clocks.items() if set(w) == {'^'}}}
        self.never = {ch for ch, ds in chans.items() if all(g in off[kind] for kind, g, _ in ds)}   # held off throughout
        self.clamped = {x for ch in chans for x in ch if x not in clocks and set(ch) & const and ch not in self.never}
        self.allow: Dict[str, Optional[int]] = {x: 0 for x in self.clamped}
        for pattern, ticks in hold or ():
            rx = re.compile(pattern)
            for x in self.nodes:
                if rx.search(x):
                    self.allow[x] = ticks
        # Bounded loss: nodes where the deck accepts a loss (its `* LOSS: regex ...` lines, read_loss); a report on such nodes
        # alone is a warning
        rxs = [re.compile(p) for p in loss or ()]
        self.loss = {x for x in self.nodes if any(rx.search(x) for rx in rxs)}


def walk(c: Circuit, periods: int = 2, warm: int = 0, shuffle: Optional[int] = None):
    """Walk `warm` periods with nothing reported (to reach a state the circuit makes itself), then `periods` periods.
    shuffle: a random seed; the channels are then visited in a new random order every tick (the result must not change).
    Returns (pic, held, errors, counts):
      pic     {node: drawn symbols, one per tick of the reported periods}: / \\ ^ v driven; - _ weakly driven or held;
              ~ stranded; E in error; ? unknown (no .ic and never reached)
      held    {node: string of 0/1 per tick}: 1 where the node is undriven (tri-state or stranded) and holds its charge
      errors  [(period, tick, kind, text, root, severity)], each place once per run. root: False for a follow-on (a
              participant's value rested on a recovery guess at the start of the tick: tainted); severity 'error', or
              'warning' for the intent rule (floating)
      counts  Counter of channel states over the reported ticks"""
    A: Dict[str, Optional[object]] = {x: c.seed.get(x) for x in c.nodes}
    pic = {x: [] for x in c.nodes}
    held = {x: [] for x in c.nodes}
    errors, seen, counts = [], set(), collections.Counter()
    rng = random.Random(shuffle) if shuffle is not None else None
    run = collections.Counter()                         # ticks each node has been undriven, up to now
    T = {x: False for x in c.nodes}                     # tainted: the value rests on a recovery guess
    c.taint = {}                                        # {node: per reported tick, T tainted or . clean}
    for period in range(-warm, periods):
        quiet = period < 0
        for t in range(c.n):
            order = c.order
            if rng:
                order = list(order)
                rng.shuffle(order)
            _tick(c, order, A, T, t, period, quiet, pic, held, errors, seen, counts)
            if not quiet:
                floating(c, held, run, period, t, errors, seen, T)
    return ({x: ''.join(w) for x, w in pic.items()}, {x: ''.join(w) for x, w in held.items()}, errors, counts)


def floating(c, held, run, period, t, errors, seen, T):
    """The intent rule: report a node undriven (tri-state or stranded) for longer than it is allowed (Circuit.allow)."""
    for x, n in c.allow.items():
        if n is None:
            continue
        run[x] = run[x] + 1 if held[x][-1] == '1' else 0
        if run[x] > n:
            why = 'it has a channel to a DC supply' if x in c.clamped and n == 0 else 'its HOLD allowance'
            text = f'{x}: undriven longer than {n} ticks ({why})'
            if ('floating', text) not in seen:
                seen.add(('floating', text))
                errors.append((period, t, 'floating', text, not T[x], 'warning'))


def static_blocks(clocks: Dict[str, str], devices):
    """Split the transistors into the adiabatic circuit and static blocks, which the walker skips.

    A block is a channel-connected group: transistors joined through the ends of their channels, where a supply (a clock or
    a DC source) joins nothing. A block whose channels reach supplies, and only DC ones (a pictogram that never changes), is
    static: CMOS logic and memory, a bias network. A block that reaches a power clock is adiabatic, ties and resets to a DC
    supply included; so is one that reaches no supply at all (the walker reports on it). Gates do not join blocks: a static
    block driven by adiabatic lines is still static. Returns (kept devices, [(sorted nodes, devices)] of the static blocks,
    {node of a static block: names of the kept transistors it gates}): those nodes are where static logic drives the adiabatic
    circuit, values the walker cannot see."""
    const = {k for k, w in clocks.items() if len(set(w)) == 1}
    parent: Dict[str, str] = {}

    def find(x):
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x
    for _, _, _, a, b in devices:
        ends = [x for x in (a, b) if x not in clocks]
        for x in ends:
            find(x)
        if len(ends) == 2:
            parent[find(ends[0])] = find(ends[1])
    supplies: Dict[str, set] = collections.defaultdict(set)
    for _, _, _, a, b in devices:
        ends = [x for x in (a, b) if x not in clocks]
        if ends:
            supplies[find(ends[0])] |= {x for x in (a, b) if x in clocks}
    static = {r for r, s in supplies.items() if s and s <= const}
    kept, blocks = [], collections.defaultdict(list)
    for d in devices:
        ends = [x for x in d[3:5] if x not in clocks]
        r = find(ends[0]) if ends else None
        (blocks[r] if r in static else kept).append(d)
    nodes = {r: sorted({x for d in ds for x in d[3:5] if x not in clocks}) for r, ds in blocks.items()}
    inside = {x: r for r, xs in nodes.items() for x in xs}
    boundary: Dict[str, List[str]] = collections.defaultdict(list)
    for name, _, g, _, _ in kept:
        if g in inside:
            boundary[g].append(name)
    return kept, [(nodes[r], blocks[r]) for r in sorted(blocks, key=lambda r: nodes[r])], dict(boundary)


def read_loss(path):
    """The deck's `* LOSS: regex ...` lines: the nodes where the designer accepts a bounded loss, such as charge left on a
    node between transistors in series and lost later. Reports on those nodes alone become warnings."""
    out = []
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            m = re.match(r'\s*\*\s*LOSS:\s*(.*)', line, re.I)
            if m:
                out += m.group(1).split()
    return out


PAIRS = {'charge sharing', 'conflict', 'stranded meets drive'}


def severity(c, kind, nodes):
    """'warning' for the intent rule (floating) and for a report whose own nodes are all declared LOSS nodes; else 'error'.
    A report's own nodes: the node it names, or the two it joins; for switching under current, the channel's two ends."""
    if kind in WARN:
        return 'warning'
    if getattr(c, 'loss', None):
        own = nodes[1:3] if kind == 'switching under current' else nodes[:2] if kind in PAIRS else nodes[:1]
        if own and all(x in c.loss for x in own):
            return 'warning'
    return 'error'


def read_hold(path):
    """The deck's `* HOLD: regex=ticks|any ...` lines, in order, as [(regex, ticks or None)]."""
    out = []
    with open(path, encoding='utf-8', errors='replace') as f:
        for line in f:
            m = re.match(r'\s*\*\s*HOLD:\s*(.*)', line, re.I)
            if m:
                for item in m.group(1).split():
                    pattern, _, n = item.rpartition('=')
                    out.append((pattern, None if n.lower() == 'any' else int(n)))
    return out


def _tick(c, order, A, T, t, period, quiet, pic, held, errors, seen, counts):
    clocks = c.clocks
    A0, T0 = dict(A), dict(T)                   # the state at the start of the tick, for root or follow-on
    pend = []                                   # this tick's reports: (kind, text, nodes, follow)
    guessed = set()                             # nodes whose symbol is a recovery guess (a drive over stranded charge)
    sym: Dict[str, Optional[str]] = {k: w[t] for k, w in clocks.items()}
    for x in c.nodes:
        sym[x] = None

    def report(kind, text, nodes=(), follow=False):
        if not quiet:
            pend.append((kind, text, tuple(nodes), follow))

    def device(kind, g):
        """'on', 'off', 'amb' (gate in error) or 'maybe' (gate stranded) for a transistor of `kind` whose gate is g."""
        want = 1 if kind == 'n' else 0
        if g in clocks:
            s = sym[g]
            return 'on' if want in (START[s], END[s]) else 'off'
        a, s = A[g], sym[g]
        if a == E or s == E:
            return 'amb'
        if a == want:
            return 'on'
        if s in START and want in (START[s], END[s]):
            return 'on'
        if a == G or s == S:
            return 'maybe'
        return 'off'

    def opening(kind, g):
        """the gate ramps toward off in this tick"""
        s = sym[g]
        return s in RAMPS and END[s] != (1 if kind == 'n' else 0)

    def channel(ch):
        """'on', 'n', 'p', 'off', 'amb' or 'maybe'."""
        st = [(kind, device(kind, g)) for kind, g, _ in c.chans[ch]]

        def kind_of(ons):
            n = any(k == 'n' and s in ons for k, s in st)
            p = any(k == 'p' and s in ons for k, s in st)
            return 'on' if n and p else 'n' if n else 'p' if p else 'off'
        lo, hi = kind_of(('on',)), kind_of(('on', 'amb', 'maybe'))
        if lo == hi:
            return lo
        return 'amb' if kind_of(('on', 'amb')) != lo else 'maybe'

    def strands(ch, w):
        """does every transistor that carries the ramp w through ch open in this tick?"""
        carriers = [(kind, g) for kind, g, _ in c.chans[ch] if device(kind, g) == 'on']
        return bool(carriers) and all(opening(kind, g) for kind, g in carriers)

    def put(z, w, why=''):
        """raise z's symbol to w in the order none < ~ < a driven symbol < E; returns whether it changed"""
        if z in clocks:
            return False
        cur = sym[z]
        if cur == w or cur == E:
            return False
        if w == E or cur is None:
            sym[z] = w
            return True
        if cur == S:                                    # a driven symbol meets stranded charge: the drive wins
            report('stranded meets drive', f'{z}: stranded, then driven {w}{why}', (z,), True)
            guessed.add(z)
            sym[z] = w
            return True
        if w == S:
            report('stranded meets drive', f'{z}: driven {cur}, also reached by stranded charge{why}', (z,), True)
            guessed.add(z)
            return False
        sym[z] = E                                      # two driven symbols
        return True

    def drive():
        """The fill: the driven symbols and E. No ~ is made or passed, and channels that only maybe conduct are left for
        spread(), so the result does not depend on the visiting order."""
        changed = True
        while changed:
            changed = False
            for ch in order:
                k = channel(ch)
                if k in ('off', 'maybe'):
                    continue
                a, b = ch
                p, q = sym[a], sym[b]
                if p is None and q is None:
                    continue
                if k == 'amb' or p == E or q == E:                      # E spreads
                    changed |= put(a, E) | put(b, E)
                    continue
                if p is not None and q is not None:
                    if p != q and not quiet:                            # two driven symbols meet: a conflict
                        report('conflict', f'{a} ({p}) and {b} ({q}) through a channel that is {k}',
                               (a, b) + tuple(g for _, g, _ in c.chans[ch]))
                        changed |= put(a, E) | put(b, E)
                    continue
                w, z = (p, b) if p is not None else (q, a)              # copy w to the undriven end z
                changed |= put(z, w)                                    # through either kind: strength is decided in weak()

    def good():
        """Drive strength: an nFET passes a 0 fully and a 1 only part way, a pFET the reverse. A node has
        an n-drive if a path of channels with a conducting nFET reaches it from a clock with its symbol, a p-drive likewise;
        drives along a path intersect, drives over parallel paths add. So n-drive plus p-drive is a strong drive, and n-drive
        twice is still n-drive. Returns {node: set of kinds}, on the finished fill."""
        have = {}
        for kind in ('n', 'p'):
            todo = [k for k in clocks if sym[k] in START]
            seen = set(todo)
            while todo:
                y = todo.pop()
                for ch in c.touch.get(y, ()):
                    z = ch[1] if ch[0] == y else ch[0]
                    if z in seen or sym[z] != sym[y] or channel(ch) not in ('on', kind):
                        continue
                    seen.add(z)
                    todo.append(z)
                    have.setdefault(z, set()).add(kind)
        return have

    NEED = {'v': {'n'}, '^': {'p'}, '/': {'n', 'p'}, '\\': {'n', 'p'}}

    def lacks(x, have):
        return sorted(NEED[sym[x]] - have.get(x, set()))

    def soft_levels():
        """A flat level driven without the kind that passes it, onto a node at the other level: the node moves only part way
        (E). Returns whether any node changed."""
        have = good()
        hit = [x for x in c.nodes if x not in clocks and sym[x] in ('^', 'v') and lacks(x, have)
               and A[x] in (0, 1) and A[x] != START[sym[x]]]
        for x in hit:
            report('weak drive', f'{x}: soft level onto the other: at {A[x]}, given {sym[x]} without {"an nFET" if lacks(x, have) == ["n"] else "a pFET"} path',
                   (x,) + tuple(g for ch in c.touch[x] for _, g, _ in c.chans[ch]))
            if not quiet:
                sym[x] = E
        return bool(hit) and not quiet

    def weak():
        """On the finished fill: a ramp without both kinds arrives a threshold late ("late ramp"); a level without the kind that
        passes it, on a node already at that level, is held within a threshold of it ("soft hold": noise margin)."""
        have = good()
        for x in c.nodes:
            if x in clocks or sym[x] not in NEED:
                continue
            miss = lacks(x, have)
            if not miss:
                continue
            via = ' or '.join({'n': 'nFET', 'p': 'pFET'}[k] for k in miss)
            if sym[x] in RAMPS:
                report('weak drive', f'{x}: late ramp: {sym[x]} reaches it with no {via} path', (x,) + tuple(g for ch in c.touch[x] for _, g, _ in c.chans[ch]))
            elif A[x] == START[sym[x]]:
                report('weak drive', f'{x}: soft hold: at {A[x]}, with no {via} path', (x,) + tuple(g for ch in c.touch[x] for _, g, _ in c.chans[ch]))

    def relabel():
        """On the finished drive: a node with a ramp that no path reaches from a clock except through channels whose
        carrying transistors all turn off in the tick is left part way: stranded."""
        ok = {k for k in clocks if sym[k] in RAMPS}
        todo = list(ok)
        while todo:
            y = todo.pop()
            w = sym[y]
            for ch in c.touch.get(y, ()):
                z = ch[1] if ch[0] == y else ch[0]
                if z in ok or sym[z] != w or channel(ch) not in ('on', 'n', 'p') or strands(ch, w):
                    continue
                ok.add(z)
                todo.append(z)
        lost = [x for x in c.nodes if sym[x] in RAMPS and x not in ok]
        for x in lost:
            via = sorted({nm for ch in c.touch[x] for kind, g, nm in c.chans[ch] if device(kind, g) == 'on' and opening(kind, g)})
            report('stranded', f'{x}: its {sym[x]} is carried only by transistors that turn off in the tick ({", ".join(via)})',
                   (x,) + tuple(g for ch in c.touch[x] for _, g, _ in c.chans[ch]))
        for x in lost:
            sym[x] = S

    def spread():
        """~ into undriven nodes: through conducting channels from stranded nodes, and through channels that maybe conduct
        (a gate at G) from a ramp or ~ (the gate rule) or across different levels (charge sharing). Only undriven nodes
        change, so the result does not depend on the order either."""
        changed = True
        while changed:
            changed = False
            for ch in order:
                k = channel(ch)
                if k in ('off', 'amb'):
                    continue
                for y, z in (ch, ch[::-1]):
                    w, v = sym[y], sym[z]
                    if w is None or v == S or v == E:
                        continue
                    if v is not None:
                        if w == S:
                            report('stranded meets drive', f'{z} ({v}) and stranded {y}', (z, y), True)
                            guessed.add(z)
                        continue
                    if w == S or (k == 'maybe' and w in RAMPS):
                        if w in RAMPS:
                            report('stranded', f'{z}: reached by {w} from {y} through a transistor whose gate is stranded',
                                   (z, y) + tuple(g for _, g, _ in c.chans[ch]))
                        changed |= put(z, S)
                    elif k == 'maybe' and w in START and A[z] in (0, 1, G) and A[z] != START[w]:
                        report('charge sharing', f'{z} ({A[z]}) and {y} ({w}) through a transistor whose gate is stranded',
                               (z, y) + tuple(g for _, g, _ in c.chans[ch]))
                        changed |= put(z, S)

    while True:                                                         # the fill and cleanup
        drive()
        if soft_levels():
            continue
        grew = False                                # a node with no level yet takes the level of a held node joined to it
        for ch in order:
            a, b = ch
            if sym[a] is None and sym[b] is None and (A[a] is None) != (A[b] is None):
                z, o = (a, b) if A[a] is None else (b, a)
                k = channel(ch)
                if A[o] in (0, 1) and (k == 'on' or (k in WELL and START[WELL[k]] == A[o])):
                    A[z] = A[o]
                    grew = True
        if grew:
            continue
        hit = set()
        for ch in order:
            a, b = ch
            if sym[a] is None and sym[b] is None and None not in (A[a], A[b]) and A[a] != A[b]:
                k = channel(ch)
                if k == 'off' or (k == 'maybe' or G in (A[a], A[b])) and not (k == 'amb' or E in (A[a], A[b])):
                    continue                                    # stranded charge: shared in the second part
                hit |= {a, b}
                if A[a] != E and A[b] != E and k != 'amb':
                    report('charge sharing', f'{a} ({A[a]}) and {b} ({A[b]})', (a, b) + tuple(g for _, g, _ in c.chans[ch]))
        if not hit or quiet:
            break
        for z in hit:
            sym[z] = E
    weak()
    relabel()
    while True:                                                         # stranded charge
        spread()
        hit = set()
        for ch in order:
            a, b = ch
            if sym[a] is None and sym[b] is None and None not in (A[a], A[b]) and A[a] != A[b]                     and channel(ch) not in ('off', 'amb') and E not in (A[a], A[b]):
                hit |= {a, b}
                report('charge sharing', f'{a} ({A[a]}) and {b} ({A[b]}): stranded', (a, b) + tuple(g for _, g, _ in c.chans[ch]))
        if not hit:
            break
        for z in hit:
            sym[z] = S

    if not quiet:                                                       # checks
        for ch in order:
            k = channel(ch)
            counts[k] += 1
            if k in ('off', 'maybe', 'amb'):
                continue
            a, b = ch
            if sym[a] in RAMPS or sym[b] in RAMPS or sym[a] == S or sym[b] == S:
                for kind, g, name in c.chans[ch]:
                    if sym[g] in RAMPS and device(kind, g) == 'on':
                        how = 'turns off' if opening(kind, g) else 'turns on'
                        report('switching under current', f'{name} {how} (gate {g}) while {a} - {b} carries a ramp', (g, a, b))
        for x in c.nodes:
            s = sym[x]
            if s in START and A[x] in (0, 1) and START[s] != A[x]:
                report('jump', f'{x}: at {A[x]}, given {s}', (x,))
            elif s in START and A[x] == G:
                report('jump', f'{x}: stranded, then given {s}', (x,))

    for r in c.rules:                                                   # rule modules
        if hasattr(r, 'check'):
            r.check(c, t, sym, A, report, quiet)

    # Taint. A node is clean at the end of the tick if a path of clean steps reaches it from a clock: each step a conducting
    # channel whose conducting transistors all have clean (or clock) gates, with no transistor switching under current in
    # it, onto a node with the same symbol, not set by a guess; or it is held (undriven) at 0, 1 or unknown and was clean
    # before. Everything else (E, ~, a guess, or reached only through tainted or switching transistors) is tainted. An
    # unknown start (no .ic) is not a guess: no report is ever made on an unknown value.
    clean = set(clocks) | {x for x in c.nodes if sym[x] is None and A[x] in (0, 1, None) and not T0[x]}
    more = True
    while more:
        more = False
        for ch in order:
            a, b = ch
            if (a in clean) == (b in clean):
                continue
            if channel(ch) not in ('on', 'n', 'p'):
                continue
            on = [(kind, g) for kind, g, _ in c.chans[ch] if device(kind, g) == 'on']
            # a gate vouches for its transistor if it is clean now, or if it already turned the transistor on at the start
            # of the tick and was clean then
            if any(g not in clean and not (g in A0 and A0[g] == (1 if kind == 'n' else 0) and not T0[g]) for kind, g in on):
                continue
            if (sym[a] in RAMPS or sym[b] in RAMPS) and any(sym[g] in RAMPS for _, g in on):
                continue
            y, z = (a, b) if a in clean else (b, a)
            if z in clocks or z in guessed or sym[z] not in START or sym[z] != sym[y]:
                continue
            clean.add(z)
            more = True
    for x in c.nodes:
        T[x] = x not in clean
        if not quiet:
            c.taint.setdefault(x, []).append('T' if T[x] else '.')
    for kind, text, nodes, follow in pend:
        if (kind, text) in seen:
            continue
        seen.add((kind, text))
        root = not follow and not any(T0.get(n, False) or A0.get(n) in (E, G) for n in nodes)
        errors.append((period, t, kind, text, root, severity(c, kind, nodes)))

    driven = set()                                                      # drawing: reached from a strongly driven clock
    todo = [k for k, w in c.raw.items() if w[t] in '/\\^v']
    seen_d = set(todo)
    while todo:
        y = todo.pop()
        for ch in c.touch.get(y, ()):
            z = ch[1] if ch[0] == y else ch[0]
            if z in seen_d or z in clocks or sym[z] != sym[y]:
                continue
            k = channel(ch)
            if k == 'on' or (k in WELL and sym[y] == WELL[k]):
                seen_d.add(z)
                driven.add(z)
                todo.append(z)

    for x in c.nodes:
        s = sym[x]
        if s == E:
            A[x] = E
            d, h = E, '0'
        elif s == S:
            A[x] = G
            d, h = S, '1'
        elif s is None:
            d = {E: E, G: S, None: '?', 1: '-', 0: '_'}[A[x]]
            h = '1'
        else:
            A[x] = END[s]
            d = s if (s in RAMPS or x in driven) else ('-' if END[s] else '_')
            h = '0'
        for r in c.rules:
            lv = r.settle(c, t, x, s) if hasattr(r, 'settle') else None
            if lv is not None:                      # a rule module sets the node's level at the end of the tick
                A[x] = lv
                T[x] = False
                d = '-' if lv else '_'
        if not quiet:
            pic[x].append(d)
            held[x].append(h)
