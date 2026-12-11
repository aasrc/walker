"""spice.py -- read an ngspice deck into what the walker needs: transistors, power clocks and starting values.

Reads the subset of ngspice that adiabatic decks use: .include, .param (with ngspice expressions), .subckt with default and
instance parameters, .if/.elseif/.else/.endif (in the deck and inside subcircuits, decided per instance), .global, .ic,
transistors (M lines, or instances of the wrapper subcircuits named nFET and pFET), .model lines (for a transistor's
polarity; one in a .if branch counts only when the branch is chosen), resistors (a low resistance is a wire), and voltage
sources (DC, PWL with r= and td= inside or after its parentheses, and PULSE; the other transient forms are refused; a
source referenced to a node another source sets is read against ground, a 0 V source between two other nodes is a wire,
any other source between two nodes is refused; nonperiodic() finds a source that changes between walked periods).
Everything else is skipped:
capacitors, behavioral sources, options, and the .control section.

    deck = read('UT_4L_CNOT.cir', {'yvar': '0'})
    deck.devices   [(name, 'n' or 'p', gate, end1, end2)]
    deck.clocks    {net: pictogram, one symbol per tick: / rising, \\ falling, ^ high, v low}
    deck.seed      {net: 0 or 1} from .ic
    deck.params    the deck's parameters, evaluated

A pictogram covers one period of the deck's `period` parameter in ticks of its `tick` parameter (period/8 if it has none),
sampled in the period `sample` (the second, by default: the first may hold a start-up).

Net names are lower case. A net inside a subcircuit instance is named by the instance path, x9.xutcola.d0t. Parameters follow
ngspice: every .param line of a scope counts, whether or not it sits in a .if branch, since ngspice resolves parameters before
it decides the branches.

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import math
import os
import re
from typing import Dict, List, Optional, Tuple

WIRE_OHMS = 100.0                       # a resistor at most this large is a wire
WRAPPERS = {'nfet': 'n', 'pfet': 'p'}   # subcircuits read as transistors (pins: drain gate source bulk)


class DeckError(Exception):
    pass


# ------------------------------------------------------------------------------------------------------------ expressions

SCALE = [('meg', 1e6), ('mil', 25.4e-6), ('t', 1e12), ('g', 1e9), ('k', 1e3), ('m', 1e-3), ('u', 1e-6), ('n', 1e-9),
         ('p', 1e-12), ('f', 1e-15), ('a', 1e-18)]
NUMBER = re.compile(r'(\d+\.?\d*|\.\d+)(e[+-]?\d+)?([a-z]*)', re.I)
FUNCS = {'floor': math.floor, 'ceil': math.ceil, 'abs': abs, 'sqrt': math.sqrt, 'ln': math.log, 'log': math.log,
         'log10': math.log10, 'exp': math.exp, 'int': lambda x: float(int(x)), 'nint': lambda x: float(round(x)),
         'min': min, 'max': max, 'pow': math.pow, 'pwr': math.pow, 'sin': math.sin, 'cos': math.cos, 'tan': math.tan,
         'atan': math.atan, 'sgn': lambda x: float((x > 0) - (x < 0)), 'round': lambda x: float(round(x))}


def number(text: str) -> float:
    """a SPICE number with an optional scale suffix and unit: 1.9V, 100u, 4f, 1meg"""
    m = NUMBER.fullmatch(text.strip())
    if not m:
        raise ValueError(text)
    v = float(m.group(1) + (m.group(2) or ''))
    suf = m.group(3).lower()
    for s, k in SCALE:
        if suf.startswith(s):
            return v * k
    return v


class Expr:
    """An ngspice expression, parsed once. Operators: ?: || && == = != < > <= >= + - * / % ^ ** ! and unary -, functions."""

    TOK = re.compile(r'\s*(\d+\.?\d*(?:e[+-]?\d+)?[a-z]*|\.\d+(?:e[+-]?\d+)?[a-z]*|[a-z_][a-z0-9_.]*|\*\*|&&|\|\||==|!=|<=|>=|'
                     r'[-+*/%^()?:,<>=!])', re.I)

    def __init__(self, text: str):
        s = text.strip()
        if len(s) >= 2 and ((s[0] == "'" and s[-1] == "'") or (s[0] == '{' and s[-1] == '}')):
            s = s[1:-1]
        self.text = s
        toks, i = [], 0
        while i < len(s):
            m = self.TOK.match(s, i)
            if not m:
                if s[i:].strip() == '':
                    break
                raise ValueError(f'cannot read {text!r} at {s[i:]!r}')
            toks.append(m.group(1))
            i = m.end()
        self.toks = toks
        self.pos = 0
        self.tree = self._ternary()
        if self.pos != len(self.toks):
            raise ValueError(f'cannot read {text!r}')

    def _peek(self):
        return self.toks[self.pos].lower() if self.pos < len(self.toks) else None

    def _take(self, want=None):
        t = self._peek()
        if want is not None and t != want:
            raise ValueError(f'{self.text!r}: expected {want!r}, found {t!r}')
        self.pos += 1
        return self.toks[self.pos - 1]

    def _ternary(self):
        c = self._binary(0)
        if self._peek() == '?':
            self._take()
            a = self._ternary()
            self._take(':')
            b = self._ternary()
            return ('?', c, a, b)
        return c

    LEVELS = [('||',), ('&&',), ('==', '=', '!='), ('<', '>', '<=', '>='), ('+', '-'), ('*', '/', '%')]

    def _binary(self, k):
        if k == len(self.LEVELS):
            return self._unary()
        a = self._binary(k + 1)
        while self._peek() in self.LEVELS[k]:
            op = self._take()
            a = (op, a, self._binary(k + 1))
        return a

    def _power(self):                   # left to right, as ngspice: 2**3**2 = 64
        a = self._atom()
        while self._peek() in ('^', '**'):
            self._take()
            t = self._peek()
            if t in ('-', '+'):                 # 2**-1: a signed exponent
                self._take()
                a = ('^', a, ('u' + t, self._atom()))
            else:
                a = ('^', a, self._atom())
        return a

    def _unary(self):                   # a sign binds looser than a power, as ngspice: -2**2 = -4
        t = self._peek()
        if t in ('-', '+', '!'):
            self._take()
            return ('u' + t, self._unary())
        return self._power()

    def _atom(self):
        t = self._take()
        if t == '(':
            a = self._ternary()
            self._take(')')
            return a
        if t[0].isdigit() or t[0] == '.':
            return ('n', number(t))
        name = t.lower()
        if self._peek() == '(':
            self._take()
            args = []
            if self._peek() != ')':
                args.append(self._ternary())
                while self._peek() == ',':
                    self._take()
                    args.append(self._ternary())
            self._take(')')
            return ('f', name, args)
        return ('v', name)

    def value(self, lookup) -> float:
        return self._ev(self.tree, lookup)

    def _ev(self, t, lookup):
        op = t[0]
        if op == 'n':
            return t[1]
        if op == 'v':
            return lookup(t[1])
        if op == 'f':
            if t[1] not in FUNCS:
                raise ValueError(f'unknown function {t[1]}')
            return float(FUNCS[t[1]](*[self._ev(a, lookup) for a in t[2]]))
        if op == '?':
            return self._ev(t[2], lookup) if self._ev(t[1], lookup) else self._ev(t[3], lookup)
        if op == 'u-':
            return -self._ev(t[1], lookup)
        if op == 'u+':
            return self._ev(t[1], lookup)
        if op == 'u!':
            return float(not self._ev(t[1], lookup))
        a, b = self._ev(t[1], lookup), self._ev(t[2], lookup)
        return float({'||': lambda: bool(a) or bool(b), '&&': lambda: bool(a) and bool(b), '==': lambda: a == b, '=': lambda: a == b,
                      '!=': lambda: a != b, '<': lambda: a < b, '>': lambda: a > b, '<=': lambda: a <= b, '>=': lambda: a >= b,
                      '+': lambda: a + b, '-': lambda: a - b, '*': lambda: a * b, '/': lambda: a / b,
                      '%': lambda: math.fmod(a, b), '^': lambda: a ** b}[op]())


class Scope:
    """Parameters, evaluated on demand (so a definition may follow its use, as in ngspice), a later definition replacing an
    earlier one, and an enclosing scope for names not defined here."""

    def __init__(self, parent: Optional['Scope'] = None):
        self.parent = parent
        self.exprs: Dict[str, str] = {}
        self.cache: Dict[str, float] = {}
        self.busy = set()

    def define(self, name: str, text: str):
        self.exprs[name.lower()] = text
        self.cache.pop(name.lower(), None)

    def get(self, name: str) -> float:
        name = name.lower()
        if name in self.cache:
            return self.cache[name]
        if name in self.exprs:
            if name in self.busy:
                if self.parent is not None:     # x=x+1 in a subcircuit refers to the enclosing x
                    return self.parent.get(name)
                raise DeckError(f'parameter {name} depends on itself')
            self.busy.add(name)
            try:
                v = Expr(self.exprs[name]).value(lambda n: self.get(n) if n != name else self._outer(name))
            finally:
                self.busy.discard(name)
            self.cache[name] = v
            return v
        return self._outer(name)

    def _outer(self, name):
        if self.parent is not None:
            return self.parent.get(name)
        raise DeckError(f'undefined parameter {name}')

    def eval(self, text: str) -> float:
        return Expr(text).value(self.get)


# ------------------------------------------------------------------------------------------------------------ the deck text

def split_tokens(line: str) -> List[str]:
    """tokens, keeping 'quoted', {braced} and (parenthesized) groups whole, and k = v as one token k=v"""
    line = re.sub(r'\s*=\s*', '=', line)
    out, cur, depth, quote = [], '', 0, None
    for ch in line:
        if quote:
            cur += ch
            if ch == quote:
                quote = None
            continue
        if ch in "'":
            quote = ch
            cur += ch
        elif ch in '({':
            depth += 1
            cur += ch
        elif ch in ')}':
            depth -= 1
            cur += ch
        elif ch.isspace() and depth == 0:
            if cur:
                out.append(cur)
            cur = ''
        else:
            cur += ch
    if cur:
        out.append(cur)
    return out


def read_lines(path: str, top: bool = True, seen=None, search=()) -> List[Tuple[str, str, int]]:
    """the deck's statements as (text, file, line), .include expanded, comments and the .control section dropped"""
    seen = seen if seen is not None else set()
    path = os.path.abspath(path)
    if path in seen:
        raise DeckError(f'{path} includes itself')
    seen.add(path)
    with open(path, encoding='utf-8', errors='replace') as f:
        raw = f.read().replace('\r\n', '\n').replace('\r', '\n').split('\n')
    stmts: List[List] = []
    control = False
    for i, line in enumerate(raw):
        if top and i == 0:
            continue                                            # the title line
        s = line.strip()
        low = s.lower()
        if control:
            if low.startswith('.endc'):
                control = False
            continue
        if low.startswith('.control'):
            control = True
            continue
        if not s or s[0] == '*':
            continue
        s = re.split(r'\s\$|^\$|\s;|//', s)[0].rstrip()             # inline comments
        if not s:
            continue
        if s[0] == '+':
            if stmts:
                stmts[-1][0] += ' ' + s[1:].strip()
            continue
        stmts.append([s, path, i + 1])
    out: List[Tuple[str, str, int]] = []
    for s, p, n in stmts:
        low = s.lower()
        if low.startswith('.end') and not low.startswith(('.ends', '.endif', '.endc')):
            break
        m = re.match(r'\.inc(?:lude)?\s+(\S+)', s, re.I)
        if m:
            name = m.group(1).strip('"\'')
            places = [os.path.dirname(p)] + list(search)
            inc = next((os.path.join(d, name) for d in places if os.path.exists(os.path.join(d, name))), None)
            if inc is None:
                raise DeckError(f'{os.path.basename(p)}:{n}: cannot find {name} (looked in {", ".join(places)})')
            out += read_lines(inc, False, seen, search)
            continue
        out.append((s, p, n))
    seen.discard(path)
    return out


class Block:
    """a scope's statements: ('param', name, text), ('if', [(cond or None, Block)]), ('elem', tokens, where), ('ic', ...),
    ('global', names); subcircuit definitions are collected apart"""

    def __init__(self):
        self.items: List[tuple] = []
        self.models: Dict[str, str] = {}    # .model name -> its type (nmos, pmos, ...): a file's top block, or a .subckt body


class Subckt:
    def __init__(self, name, ports, defaults, body, where):
        self.name, self.ports, self.defaults, self.body, self.where = name, ports, defaults, body, where


def parse(stmts) -> Tuple[Block, Dict[str, Subckt]]:
    subs: Dict[str, Subckt] = {}
    top = Block()
    stack = [top]                       # blocks being filled
    ifs: List[list] = []                # open .if: [branches, block stack depth]
    sub_stack: List[tuple] = []
    for s, path, n in stmts:
        where = f'{os.path.basename(path)}:{n}'
        toks = split_tokens(s)
        key = toks[0].lower()
        if key == '.subckt':
            if len(toks) < 2:
                raise DeckError(f'{where}: .subckt without a name')
            name = toks[1].lower()
            ports, defaults = [], {}
            for t in toks[2:]:
                if '=' in t:
                    k, v = t.split('=', 1)
                    defaults[k.lower()] = v
                elif t.lower() == 'params:':
                    continue
                else:
                    ports.append(t.lower())
            body = Block()
            sub_stack.append((name, ports, defaults, body, where, len(stack)))
            stack.append(body)
        elif key == '.ends':
            if not sub_stack:
                raise DeckError(f'{where}: .ends without .subckt')
            name, ports, defaults, body, w0, depth = sub_stack.pop()
            if len(stack) != depth + 1:
                raise DeckError(f'{where}: .ends {name} inside an open .if')
            stack.pop()
            subs.setdefault(name, Subckt(name, ports, defaults, body, w0))
        elif key == '.if':
            b = Block()
            item = ('if', [(s[3:].strip(), b)])
            stack[-1].items.append(item)
            ifs.append(item)
            stack.append(b)
        elif key in ('.elseif', '.else'):
            if not ifs:
                raise DeckError(f'{where}: {key} without .if')
            stack.pop()
            b = Block()
            ifs[-1][1].append((s[len(key):].strip() if key == '.elseif' else None, b))
            stack.append(b)
        elif key == '.endif':
            if not ifs:
                raise DeckError(f'{where}: .endif without .if')
            stack.pop()
            ifs.pop()
        elif key == '.param':
            for t in toks[1:]:
                if '=' in t:
                    k, v = t.split('=', 1)
                    stack[-1].items.append(('param', k.lower(), v))
        elif key == '.ic':
            for t in toks[1:]:
                m = re.match(r'v\(([^)]+)\)=(.+)', t, re.I)
                if m:
                    stack[-1].items.append(('ic', m.group(1).lower(), m.group(2), where))
        elif key == '.global':
            stack[-1].items.append(('global', [t.lower() for t in toks[1:]]))
        elif key == '.model':
            if len(toks) >= 3:          # .model NAME TYPE (...): the type says a transistor's polarity, not its name
                typ = re.match(r'[a-z0-9]*', toks[2].lower()).group(0)
                pair = (toks[1].lower(), re.sub(r'\.\d+$', '', toks[1].lower()))   # binned nch.1 answers for nch
                if len(stack) > (sub_stack[-1][5] + 1 if sub_stack else 1):
                    stack[-1].items.append(('model', pair, typ))   # in a .if branch: counts only if the branch is chosen
                else:
                    own = sub_stack[-1][3] if sub_stack else top   # a .model inside a .subckt is local to it (ngspice)
                    own.models[pair[0]] = typ
                    own.models.setdefault(pair[1], typ)
        elif key.startswith('.'):
            continue                    # .options, .tran, .csparam, .lib ... : not needed
        else:
            stack[-1].items.append(('elem', toks, where))
    if sub_stack:
        raise DeckError(f'.subckt {sub_stack[-1][0]} ({sub_stack[-1][4]}) has no .ends')
    if ifs:
        raise DeckError('a .if has no .endif')
    return top, subs


def branch_models(items) -> Dict[str, str]:
    """{model name: type} of the .model items among chosen items (those that sat in .if branches)"""
    out: Dict[str, str] = {}
    for it in items:
        if it[0] == 'model':
            out[it[1][0]] = it[2]
            out.setdefault(it[1][1], it[2])
    return out


def all_params(block: Block):
    """every .param of the block, in order, whatever .if branch it is in (ngspice resolves them before the branches)"""
    for it in block.items:
        if it[0] == 'param':
            yield it[1], it[2]
        elif it[0] == 'if':
            for _, b in it[1]:
                yield from all_params(b)


def chosen(block: Block, scope: Scope, where='') -> List[tuple]:
    """the block's items with each .if replaced by its chosen branch"""
    out = []
    for it in block.items:
        if it[0] == 'if':
            for cond, b in it[1]:
                if cond is None or scope.eval(cond.strip()):
                    out += chosen(b, scope)
                    break
        else:
            out.append(it)
    return out


# ------------------------------------------------------------------------------------------------------------ elaboration

class Deck:
    def __init__(self):
        self.devices: List[Tuple[str, str, str, str, str]] = []
        self.clocks: Dict[str, str] = {}
        self.seed: Dict[str, int] = {}
        self.params: Dict[str, float] = {}
        self.sources: Dict[str, tuple] = {}
        self.wires: Dict[str, str] = {}
        self.ticks = 8
        self.periods = 1
        self.vp = 1.0


class _Elab:
    def __init__(self, subs, glob):
        self.subs = subs
        self.glob = glob                # global net names
        self.parent: Dict[str, str] = {}
        self.devices, self.sources, self.ics = [], [], []
        self.models: Dict[str, str] = {}   # the top level's .model lines
        self.local: List[Dict[str, str]] = []   # the .model lines of the subcircuits being elaborated, innermost last

    def find(self, x):
        while self.parent.get(x, x) != x:
            self.parent[x] = self.parent.get(self.parent[x], self.parent[x])
            x = self.parent[x]
        return x

    def join(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            # keep the shorter (higher-level) name, ground first
            keep, drop = sorted((a, b), key=lambda n: (n not in ('0', 'gnd'), n.count('.'), len(n), n))
            self.parent[drop] = keep

    def net(self, name, prefix, ports):
        name = name.lower()
        if name in ports:
            return ports[name]
        if name in ('0', 'gnd') or name in self.glob or not prefix:
            return '0' if name == 'gnd' else name
        return f'{prefix}.{name}'

    def run(self, block: Block, scope: Scope, prefix: str, ports: Dict[str, str], depth=0):
        if depth > 60:
            raise DeckError(f'subcircuits nested too deep at {prefix}')
        items = chosen(block, scope)
        cond = branch_models(items)                     # .model lines in the chosen .if branches: they apply to the whole
        if cond:                                        # block, as the block's own do (a .model may follow its devices)
            self.local.append(cond)
        for it in items:
            kind = it[0]
            if kind == 'global':
                self.glob.update(it[1])
            elif kind == 'ic':
                _, node, text, where = it
                try:
                    v = scope.eval(text)
                except Exception as e:
                    raise DeckError(f'{where}: .ic V({node}): {e}')
                self.ics.append((self.net(node, prefix, ports), v))
            elif kind == 'elem':
                self.element(it[1], it[2], scope, prefix, ports, depth)
        if cond:
            self.local.pop()

    def element(self, toks, where, scope, prefix, ports, depth):
        name = toks[0].lower()
        path = f'{prefix}.{name}' if prefix else name
        c = name[0]
        if c == 'x':
            nodes = [t for t in toks[1:] if '=' not in t]
            if not nodes:
                raise DeckError(f'{where}: {toks[0]} names no subcircuit')
            sub = nodes[-1].lower()
            nodes = [self.net(n, prefix, ports) for n in nodes[:-1]]
            if sub in WRAPPERS:
                if len(nodes) < 3:
                    raise DeckError(f'{where}: {toks[0]}: a transistor needs drain, gate and source')
                self.devices.append((path, WRAPPERS[sub], nodes[1], nodes[0], nodes[2]))
                return
            if sub not in self.subs:
                raise DeckError(f'{where}: {toks[0]}: no subcircuit {sub}')
            d = self.subs[sub]
            if len(nodes) != len(d.ports):
                raise DeckError(f'{where}: {toks[0]}: {len(nodes)} nodes for {sub}, which has {len(d.ports)} ports')
            inner = Scope(scope)                        # the caller's parameters reach the child, as in ngspice
            for k, v in d.defaults.items():
                inner.define(k, v)
            for t in toks[1:]:
                if '=' in t:
                    k, v = t.split('=', 1)
                    inner.define(k, str(scope.eval(v)))
            for k, v in all_params(d.body):
                inner.define(k, v)
            if any(re.match(r'm=(?!=)', t, re.I) for t in toks[1:]) and 'm' not in {k.lower() for k in d.defaults}:
                raise DeckError(f'{where}: {toks[0]}: m= on an instance of {sub}, which declares no parameter m: ngspice '
                                'then sets the m of devices inside (replacing their own, and refusing some subcircuits), '
                                'which walker does not read; declare m on the .subckt line to pass it as a parameter')
            self.local.append(d.body.models)
            self.run(d.body, inner, path, dict(zip(d.ports, nodes)), depth + 1)
            self.local.pop()
        elif c == 'm':
            if len(toks) < 6:
                raise DeckError(f'{where}: {toks[0]}: too few fields')
            d, g, s = (self.net(n, prefix, ports) for n in toks[1:4])
            model = toks[5].lower()
            typ = next((m[model] for m in reversed(self.local) if model in m), self.models.get(model))
            if typ in ('nmos', 'pmos'):                 # declared: the .model line decides
                kind = typ[0]
            elif typ is not None:
                raise DeckError(f'{where}: {toks[0]}: model {toks[5]} is a {typ}, not nmos or pmos')
            elif 'pfet' in model or 'pmos' in model or model.startswith('p'):
                kind = 'p'                              # no .model walker read (a .lib, say): the name, if it says
            elif 'nfet' in model or 'nmos' in model or model.startswith('n'):
                kind = 'n'
            else:
                raise DeckError(f'{where}: {toks[0]}: model {toks[5]}: no .model line declares it nmos or pmos, '
                                'and its name does not say; give the deck its .model line')
            self.devices.append((path, kind, g, d, s))
        elif c == 'r':
            if len(toks) < 4:
                raise DeckError(f'{where}: {toks[0]}: a resistor needs two nodes and a value')
            vals, opts = [], {}
            for t in toks[3:]:
                k = re.match(r'([a-z]\w*)=(?!=)(.*)$', t, re.I | re.S)    # r=5, m=2; not (sel==1)?1:1000
                if k:
                    opts[k.group(1).lower()] = k.group(2)
                else:
                    vals.append(t)
            text = opts.pop('r', None) or opts.pop('resistance', None)
            if (text is None and len(vals) != 1) or (text is not None and vals):
                raise DeckError(f'{where}: {toks[0]}: walker reads a resistor as two nodes, one value and m=; this one '
                                f'has {" ".join(toks[3:])}')
            other = sorted(set(opts) - {'m', 'ac', 'noisy'})
            if other:                                   # each of these can change the resistance walker reads
                raise DeckError(f'{where}: {toks[0]}: {", ".join(k + "=" for k in other)}: walker reads a resistor\'s '
                                'value and m= only')
            try:
                ohms = scope.eval(text if text is not None else vals[0])
                m = scope.eval(opts.get('m', '1'))
            except Exception as ex:                     # refused, not skipped: a short walker cannot see is a wrong answer
                raise DeckError(f'{where}: {toks[0]}: cannot evaluate the resistance {" ".join(toks[3:])}: {ex}')
            if m <= 0:
                raise DeckError(f'{where}: {toks[0]}: m={m}: a multiplier must be positive')
            ohms = ohms / m                             # m in parallel
            if ohms <= WIRE_OHMS:
                self.join(self.net(toks[1], prefix, ports), self.net(toks[2], prefix, ports))
        elif c == 'v':
            if len(toks) < 3:
                return
            p, n = self.net(toks[1], prefix, ports), self.net(toks[2], prefix, ports)
            self.sources.append((path, p, n, toks[3:], scope, where))


def _root(self):
    s = self
    while s.parent is not None:
        s = s.parent
    return s


Scope.root = _root


TRANSIENT = ('pwl', 'pulse', 'sin', 'exp', 'sffm', 'am', 'pat', 'trnoise', 'trrandom')


def source_wave(fields, scope, where):
    """(dc, [(t, v)], repeat) of a V source's fields. Read: DC, PWL (with r= and td=) and PULSE (V1 V2 TD TR TF PW PER NP,
    turned into the equivalent PWL). The other transient forms (SIN, EXP, SFFM, AM, PAT, TRNOISE, TRRANDOM) are refused:
    walker would otherwise read such a source as its DC value. AC and DISTOF values are skipped."""
    fl = []
    for f in fields:                                    # 'pwl (...)' written with a space is one field
        if fl and f.startswith('(') and fl[-1].lower() in TRANSIENT:
            fl[-1] += f
        else:
            fl.append(f)
    dc, pts, rep = None, [], None
    opt, pwl = {}, False

    def pwl_option(x):                                  # r= and td= of a PWL, inside its parentheses or after them
        k, v = x.split('=', 1)
        if k.lower() not in ('r', 'td'):
            raise DeckError(f'source option {k}= is not read by walker (it reads r= and td= of a PWL)')
        if k.lower() in opt:
            raise DeckError(f'PWL option {k}= given twice')
        opt[k.lower()] = scope.eval(v)
    i = 0
    while i < len(fl):
        f = fl[i]
        low = f.lower()
        if low == 'dc' and i + 1 < len(fl):
            dc = scope.eval(fl[i + 1])
            i += 2
            continue
        if low in ('ac', 'distof1', 'distof2'):         # small-signal values: no part of the transient
            i += 1
            for _ in range(2):
                if i < len(fl) and re.match(r"^[{'(\d.+-]", fl[i]):
                    i += 1
            continue
        m = re.match(r'([a-z]+)\s*\((.*)\)$', f, re.I | re.S)
        form = m.group(1).lower() if m else None
        if form in TRANSIENT and pts:
            raise DeckError(f'two transient forms in one source')
        if form == 'pwl':
            toks = split_tokens(m.group(2).replace(',', ' '))
            for x in toks:                              # options inside the parentheses: r=, td=
                if '=' in x:
                    pwl_option(x)
            vals = [scope.eval(x) for x in toks if '=' not in x]
            if len(vals) % 2 or not vals:
                raise DeckError(f'PWL needs time-value pairs')
            pts = [(tt, v) for tt, v in zip(vals[0::2], vals[1::2])]
            pwl = True
            i += 1
            continue
        if form == 'pulse':
            vals = [scope.eval(x) for x in split_tokens(m.group(2).replace(',', ' '))]
            if len(vals) < 2:
                raise DeckError(f'PULSE needs at least V1 and V2')
            v1, v2 = vals[0], vals[1]
            td, tr, tf, pw, per = (vals[k] if len(vals) > k else d for k, d in ((2, 0.0), (3, 0.0), (4, 0.0),
                                                                                  (5, None), (6, None)))
            if tr <= 0 or (pw is not None and tf <= 0):
                raise DeckError('PULSE with a rise or fall time of 0 or none: ngspice then uses the .tran step, '
                                'which walker does not read; give both')
            np_ = vals[7] if len(vals) > 7 else None
            if np_ is not None and np_ != int(np_):
                raise DeckError(f'PULSE pulse count {np_} is not a whole number')
            np_ = int(np_) if np_ is not None and np_ > 0 else None   # NP 0 (or less): no limit, as in ngspice
            if pw is None:                              # one rise, then V2 for good
                pts = [(0.0, v1), (td, v1), (td + tr, v2)]
            else:
                one = [(tr, v2), (tr + pw, v2), (tr + pw + tf, v1)]
                if per is not None and per > 0 and per < tr + pw + tf:
                    raise DeckError(f'PULSE period {per} is shorter than its rise, width and fall')
                pts = [(0.0, v1), (td, v1)]
                if per is None or per <= 0:
                    pts += [(td + a, b) for a, b in one]
                elif np_ is not None:                   # NP pulses, then V1
                    for k in range(np_):
                        pts += [(td + k * per + a, b) for a, b in one] + [(td + (k + 1) * per, v1)]
                else:                                   # one period, repeated from TD
                    pts += [(td + a, b) for a, b in one] + [(td + per, v1)]
                    rep = td
            i += 1
            continue
        if form in TRANSIENT:
            raise DeckError(f'a {form.upper()} source: walker reads DC, PWL and PULSE sources only')
        if '=' in f:
            pwl_option(f)
        elif re.match(r"^[{'(\d.+-]", f) and dc is None and not pts:
            try:
                dc = scope.eval(f)
            except Exception:
                pass
        i += 1
    if opt and not pwl:
        raise DeckError(f'{"/".join(k + "=" for k in opt)} with no PWL: walker reads r= and td= of a PWL only')
    if pwl:
        td = opt.get('td', 0.0)
        pts = [(tt + td, v) for tt, v in pts]
        if 'r' in opt:
            rep = opt['r'] + td
    return dc, pts, rep


def pwl_at(pts, rep, t):
    if not pts:
        return None
    if rep is not None and t > pts[-1][0] and pts[-1][0] > rep:
        t = rep + math.fmod(t - rep, pts[-1][0] - rep)
    if t <= pts[0][0]:
        return pts[0][1]
    for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
        if t0 <= t <= t1:
            return v0 if t1 == t0 else v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return pts[-1][1]


def add_wave(base, w, sign, where, name):
    """the waveform base + sign * w (a source's own waveform w on top of the node it is referenced to)"""
    (bdc, bpts, brep), (dc, pts, rep) = base, w
    bc, c = bdc or 0.0, dc or 0.0
    if bpts and pts:
        raise DeckError(f'{where}: {name}: a PWL or PULSE source referenced to a node another changing source sets: '
                        'walker does not add two changing waveforms')
    if pts:
        return bc + sign * c, [(t, bc + sign * v) for t, v in pts], rep
    if bpts:
        return bc + sign * c, [(t, v + sign * c) for t, v in bpts], brep
    return bc + sign * c, [], None


def breakpoints(pts, rep, u, w):
    """the times strictly between u and w at which a PWL (pts, repeating from rep) has a corner, repeats included"""
    out = [t for t, _ in pts if u < t < w]
    last = pts[-1][0]
    if rep is not None and last > rep and w > last:
        L = last - rep
        n = max(1, int((u - last) // L))
        while rep + n * L < w:
            out += [t + n * L for t, _ in pts if t >= rep and u < t + n * L < w]
            n += 1
    return sorted(out)


def wave_ticks(deck, dc, pts, rep, k):
    """a source's picture in period sample + k: one symbol per tick, / rising, \\ falling, ^ high, v low. It is read from
    two samples a tick, at 2% and 98% of it; a PWL is straight between its corners, so checking the corners between two
    samples finds a change the samples miss: a source that crosses half the supply more than once between two samples (a
    pulse within a tick) is refused."""
    hi = lambda v: v > 0.5 * deck.vp
    if not pts:
        v = dc if dc is not None else 0.0
        return ('^' if hi(v) else 'v') * deck.ticks
    t0 = (deck.sample + k) * deck.period
    times = [t0 + (t + f) * deck.tick for t in range(deck.ticks) for f in (0.02, 0.98)] + [t0 + deck.period + 0.02 * deck.tick]
    state = [hi(pwl_at(pts, rep, t)) for t in times]
    for j in range(len(times) - 1):
        u, w = times[j], times[j + 1]
        seq = [state[j]] + [hi(pwl_at(pts, rep, t)) for t in breakpoints(pts, rep, u, w)] + [state[j + 1]]
        if sum(x != y for x, y in zip(seq, seq[1:])) > 1:
            raise DeckError(f'it changes more than once between {u:.4g} s and {w:.4g} s (tick {j // 2} of period '
                            f'{deck.sample + k}), where walker reads it by two samples a tick: give it a change no '
                            'faster than a tick')
    s = ''
    for t in range(deck.ticks):
        a, b = state[2 * t], state[2 * t + 1]
        s += '/' if (not a and b) else '\\' if (a and not b) else '^' if a else 'v'
    return s


def nonperiodic(deck, periods, nodes=None):
    """[(source, node, k)] for each source that walker would misread: its picture in period sample + k, k < periods, differs
    from the sampled period's, which walker repeats"""
    out = []
    for node, (name, dc, pts, rep) in deck.sources.items():
        if nodes is not None and node not in nodes or not pts:
            continue
        for k in range(1, periods):
            try:
                pic = wave_ticks(deck, dc, pts, rep, k)
            except DeckError as ex:
                raise DeckError(f'{name} ({node}): {ex}')
            if pic != deck.clocks[node]:
                out.append((name, node, k))
                break
    return out


def read(path: str, defs: Optional[Dict[str, str]] = None, sample: int = 1, include=()) -> Deck:
    """read a deck; defs override its parameters (as text). xvar and yvar default to the deck's xl and yl, the values of its
    first run when its control section sweeps them. An .include is looked for beside the file that includes it, then in the
    folders of `include`, then in common/ and lib/ folders above the deck (the layout of aasrc/4LAL)."""
    search, d = list(include), os.path.dirname(os.path.abspath(path))
    for _ in range(3):                                  # common/ and lib/ in the folders above the deck (aasrc/4LAL's layout)
        d = os.path.dirname(d)
        search += [os.path.join(d, f) for f in ('common', 'lib') if os.path.isdir(os.path.join(d, f))]
    stmts = read_lines(path, search=search)
    top, subs = parse(stmts)
    scope = Scope()
    for k, v in all_params(top):
        scope.define(k, v)
    defs = {k.lower(): str(v) for k, v in (defs or {}).items()}
    for var, first in (('xvar', 'xl'), ('yvar', 'yl')):
        if var not in defs and first in scope.exprs:
            defs[var] = scope.exprs[first]
    for k, v in defs.items():
        scope.define(k, v)
    e = _Elab(subs, set())
    e.models = top.models
    for it in chosen(top, scope):                       # .global first: it applies to subcircuits read before it
        if it[0] == 'global':
            e.glob.update(it[1])
    e.run(top, scope, '', {})
    deck = Deck()
    can = e.find
    for k in list(scope.exprs):
        try:
            deck.params[k] = scope.get(k)
        except Exception:
            pass
    deck.vp = deck.params.get('vv', deck.params.get('vp', 1.0))
    period = deck.params.get('period')
    if period is None:
        raise DeckError('the deck has no period parameter')
    tick = deck.params.get('tick', period / 8)
    deck.ticks = int(round(period / tick))
    deck.periods = int(deck.params.get('periods', 1))
    hi = lambda v: v > 0.5 * deck.vp
    deck.sample, deck.period, deck.tick = sample, period, tick
    clocks = {'0': 'v' * deck.ticks}
    waves = []
    for name, p, n, fields, sc, where in e.sources:
        try:
            waves.append((name, p, n, source_wave(fields, sc, where), where))
        except Exception as ex:
            raise DeckError(f'{where}: {name}: {ex}')
    known = {can('0'): (0.0, [], None)}                # node -> its waveform against ground
    placed, todo = [], waves
    while todo:                                         # a source on a node another source sets (a DC reference, say)
        left = []                                       # is placed once that node is known
        for name, p, n, w, where in todo:
            P, N = can(p), can(n)
            if N in known:
                node, wave = P, add_wave(known[N], w, 1, where, name)
            elif P in known:
                node, wave = N, add_wave(known[P], w, -1, where, name)
            else:
                left.append((name, p, n, w, where))
                continue
            known.setdefault(node, wave)
            placed.append((name, node, wave, where))
        if len(left) == len(todo):
            break
        todo = left
    for name, p, n, (dc, pts, rep), where in todo:      # between two nodes no source sets: a 0 V meter is a wire
        if not pts and not dc:
            e.join(p, n)
            continue
        raise DeckError(f'{where}: {name}: a source between {p} and {n}, neither of them ground or a node another source '
                        'sets: walker reads sources referenced to ground, directly or through other sources')
    for name, node, (dc, pts, rep), where in placed:
        try:
            s = wave_ticks(deck, dc, pts, rep, 0)
        except DeckError as ex:
            raise DeckError(f'{where}: {name} ({node}): {ex}')
        if node in clocks and clocks[node] != s:
            raise DeckError(f'{where}: {name} drives {node}, which another source drives differently')
        clocks[node] = s
        deck.sources[node] = (name, dc, pts, rep)
    deck.clocks = clocks
    deck.devices = [(nm, k, can(g), can(a), can(b)) for nm, k, g, a, b in e.devices]
    for node, v in e.ics:
        deck.seed[can(node)] = 1 if hi(v) else 0
    deck.wires = {x: can(x) for x in e.parent if can(x) != x}
    return deck



def reset_seed(deck: Deck) -> Tuple[Dict[str, int], List[str]]:
    """Starting values from a simple reset: a transistor whose gate is a source that turns it on at time 0 and holds it off in
    the period walker samples (a reset signal and its complement, released once power is stable), joining a node to a DC
    supply, starts that node at the supply's level. Returns ({node: 0 or 1} for nodes without a .ic, [the reset sources]).
    A node two resets would start at different levels is left out."""
    hi = lambda v: v > 0.5 * deck.vp
    on_at_0 = {}                                        # source net -> the kind of transistor it turns on at time 0
    for k, (name, dc, pts, rep) in deck.sources.items():
        w = deck.clocks.get(k, '')
        if pts and len(set(w)) == 1:
            v0 = pwl_at(pts, rep, 0.0)
            if hi(v0) and w[0] == 'v':
                on_at_0[k] = 'n'
            elif not hi(v0) and w[0] == '^':
                on_at_0[k] = 'p'
    dc = {k: (1 if w[0] == '^' else 0) for k, w in deck.clocks.items() if len(set(w)) == 1 and k not in on_at_0}
    out, bad, used = {}, set(), set()
    for _, kind, g, a, b in deck.devices:
        if on_at_0.get(g) != kind:
            continue
        for x, y in ((a, b), (b, a)):
            if y in dc and x not in deck.clocks and x not in deck.seed:
                used.add(g)
                if out.get(x, dc[y]) != dc[y]:
                    bad.add(x)
                out[x] = dc[y]
    for x in bad:
        del out[x]
    return out, sorted(deck.sources[g][0] for g in used)

# ------------------------------------------------------------------------------------------------------------- subcircuits

class Cell:
    """one subcircuit elaborated as the top level: its ports are top-level nets named by the port"""

    def __init__(self):
        self.name = ''
        self.ports: List[str] = []
        self.devices: List[Tuple[str, str, str, str, str]] = []
        self.seed: Dict[str, int] = {}
        self.params: Dict[str, float] = {}
        self.where = ''
        self.joined: List[List[str]] = []                # groups of ports that are one net inside the cell
        self.sources: List[str] = []                     # sources inside the cell other than 0 V ones: not read


def _search(path, include):
    search, d = list(include), os.path.dirname(os.path.abspath(path))
    for _ in range(3):
        d = os.path.dirname(d)
        search += [os.path.join(d, f) for f in ('common', 'lib') if os.path.isdir(os.path.join(d, f))]
    return search


def library(path: str, include=(), with_files=()) -> Tuple[Block, Dict[str, Subckt], List[str]]:
    """the file's top block and subcircuits, the subcircuits of `with_files` added where the file lacks them, and the names
    of the file's own subcircuits in order"""
    search = _search(path, include)
    top, subs = parse(read_lines(path, search=search))
    own = sorted(subs, key=lambda k: int(subs[k].where.rsplit(':', 1)[1]))
    own = [k for k in own if subs[k].where.rsplit(':', 1)[0] == os.path.basename(path)]
    for w in with_files:
        wtop, more = parse(read_lines(w, search=search))
        for k, v in more.items():
            subs.setdefault(k, v)
        for k, v in wtop.models.items():
            top.models.setdefault(k, v)
    return top, subs, own


def read_subckt(top: Block, subs: Dict[str, Subckt], name: str, defs: Optional[Dict[str, str]] = None) -> Cell:
    """elaborate subcircuit `name` with its ports as top-level nets, its parameters at their defaults (or defs). The
    levels a deck's .ic lines use, vv and gg, are 1 and 0 unless the file sets them."""
    sub = subs[name.lower()]
    scope = Scope()
    scope.define('vv', '1')
    scope.define('gg', '0')
    for k, v in all_params(top):
        scope.define(k, v)
    inner = Scope(scope)
    for k, v in sub.defaults.items():
        inner.define(k, v)
    for k, v in (defs or {}).items():
        inner.define(k.lower(), str(v))
    for k, v in all_params(sub.body):
        inner.define(k, v)
    e = _Elab(subs, set())
    e.models = top.models
    for it in chosen(top, scope):
        if it[0] == 'global':
            e.glob.update(it[1])
    e.local.append(branch_models(chosen(top, scope)))  # the file's .model lines in chosen .if branches
    e.local.append(sub.body.models)
    e.run(sub.body, inner, '', {p: p for p in sub.ports})
    other = []
    for nm, p, n, fields, sc, where in e.sources:       # a 0 V source (a current meter) is a wire, so a meter between two
        try:                                            # ports joins them as a low resistance would; walked alone, the
            dc, pts, rep = source_wave(fields, sc, where)   # cell's ports are its only drivers, so another source is
        except Exception as ex:                         # reported, not read
            raise DeckError(f'{where}: {nm}: {ex}')
        if not pts and not dc:
            e.join(p, n)
        else:
            other.append(f'{nm} ({p}, {n})')
    cell = Cell()
    cell.sources = other
    cell.name, cell.ports, cell.where = sub.name, list(sub.ports), sub.where
    can = e.find
    for k in list(inner.exprs):
        try:
            cell.params[k] = inner.get(k)
        except Exception:
            pass
    cell.devices = [(nm, k, can(g), can(a), can(b)) for nm, k, g, a, b in e.devices]
    for node, v in e.ics:
        cell.seed[can(node)] = 1 if v > 0.5 else 0
    groups: Dict[str, List[str]] = {}                   # ports that a wire (a low resistance) joins inside the cell: walked
    for p in sub.ports:                                 # alone, each port is driven on its own, so the join must be said
        groups.setdefault(can(p), []).append(p)
    for g in sorted({'0'} | set(e.glob)):               # a port joined to ground or another global net: walked alone the
        if can(g) in groups and g not in sub.ports:     # port is driven on its own, and the short would not show
            groups[can(g)].append(f'global net {g}' + (' (ground)' if g == '0' else ''))
    cell.joined = [g for g in groups.values() if len(g) > 1]
    return cell
