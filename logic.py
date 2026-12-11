"""logic.py -- write BDD functions as equations and as Verilog.

    text(m, f)          the shorter of a sum of products (an irredundant cover) and an exclusive-or of products
    sop(m, f)           [{name: 0 or 1}] an irredundant sum of products (Minato's ISOP)
    anf(m, f)           [[name]] the exclusive-or of products (algebraic normal form), [] being the constant 1
    verilog(name, inputs, outputs, m)   a combinational module: outputs = [(name, function)]
    solve(m, f, names)  f as substitutions x = g and a residual (to write a set of starting words as relations)

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

import re
from typing import Dict, List, Sequence, Tuple


def _top(m, f):
    return m.level[f]


class TooBig(Exception):
    """a sum of products with more than the products allowed"""


MOST = 20000                                    # the most products text() writes in one sum


def sop(m, f: int, care: int = 1, most: int = 0) -> List[Dict[str, int]]:
    """an irredundant sum of products of f, each product {variable: 1 or 0}; outside `care` the value is free. With
    `most`, raises TooBig as soon as a cover needs more products than that (the complement of an OR of n products of
    two variables needs 2^n)"""
    memo = {}

    def isop(lo: int, up: int):                # a cover c with lo <= c <= up; returns (cubes, function)
        if lo == 0:
            return [], 0
        if up == 1:
            return [{}], 1
        k = (lo, up)
        if k in memo:
            return memo[k]
        v = min(m.level[lo], m.level[up])
        name = m.names[v]
        l0, l1 = m._cof(lo, v)
        u0, u1 = m._cof(up, v)
        c0, f0 = isop(m.and_(l0, m.not_(u1)), u0)
        c1, f1 = isop(m.and_(l1, m.not_(u0)), u1)
        rest_lo = m.or_(m.and_(l0, m.not_(f0)), m.and_(l1, m.not_(f1)))
        cs, fs = isop(rest_lo, m.and_(u0, u1))
        x = m.node(v, 0, 1)
        if most and len(c0) + len(c1) + len(cs) > most:
            raise TooBig()
        out = [dict(c, **{name: 0}) for c in c0] + [dict(c, **{name: 1}) for c in c1] + cs
        fn = m.or_(m.or_(m.and_(m.not_(x), f0), m.and_(x, f1)), fs)
        memo[k] = (out, fn)
        return out, fn
    return isop(m.and_(f, care), m.or_(f, m.not_(care)))[0]


def anf(m, f: int, most: int = 20, terms: int = 0):
    """f as an exclusive-or of products of variables, or None if f depends on more than `most` variables or (with
    `terms`) needs more products than that. Read off the BDD: with x its top variable, f = f0 ^ x & (f0 ^ f1)."""
    if len(m.support(f)) > most:
        return None
    memo = {}

    def rec(g):
        if g == 0:
            return []
        if g == 1:
            return [()]
        if g in memo:
            return memo[g]
        v = m.level[g]
        g0, g1 = m._cof(g, v)
        out = rec(g0) + [(m.names[v],) + t for t in rec(m.xor(g0, g1))]
        if terms and len(out) > terms:
            raise TooBig()
        memo[g] = out
        return out
    try:
        found = rec(f)
    except TooBig:
        return None
    return sorted((sorted(t, key=natural) for t in found), key=lambda t: (len(t), [natural(n) for n in t]))


def natural(name: str):
    """a sort key that puts a2 before a10"""
    return [(0, int(t), '') if t.isdigit() else (1, 0, t) for t in re.findall(r'\d+|\D+', name)]


def sop_text(cubes, ops=('!', '&', ' | ')) -> str:
    """the products in a fixed order (by their variables, in natural order, then by polarity), so that a cover prints the
    same whatever the BDD's variable order"""
    neg, conj, disj = ops
    if not cubes:
        return '0'
    if cubes == [{}]:
        return '1'
    rows = [sorted(c.items(), key=lambda kv: natural(kv[0])) for c in cubes]
    rows.sort(key=lambda r: [(natural(n), b) for n, b in r])
    return disj.join(conj.join((n if b else neg + n) for n, b in r) or '1' for r in rows)


def anf_text(terms, ops=('!', '&', ' ^ ')) -> str:
    neg, conj, xor = ops
    if not terms:
        return '0'
    one = [] in terms
    rest = [t for t in terms if t]
    body = xor.join(conj.join(t) for t in rest)
    if not one:
        return body
    if len(rest) == 1 and len(rest[0]) == 1:
        return neg + rest[0][0]
    return f'{neg}({body})' if rest else '1'


def cover(m, cubes) -> int:
    r = 0
    for c in cubes:
        r = m.or_(r, m.cube(c))
    return r


def text(m, f: int, ops=('!', '&', ' | ', ' ^ '), care: int = 1) -> str:
    """f written out: the sum of products, or the exclusive-or of products when that has fewer literals. Outside `care`
    (a function) the value is free: the shortest form that equals f where care is 1."""
    if care != 1:
        if m.and_(f, care) == 0:
            return '0'
        if m.and_(m.not_(f), care) == 0:
            return '1'
    elif f in (0, 1):
        return str(f)
    try:
        s = sop(m, f, care, MOST)
        best, lits = sop_text(s, ops[:3]), sum(len(c) for c in s)
    except TooBig:                              # too large a sum of products: the complement's, negated
        try:
            s = sop(m, m.not_(f), care, MOST)
            body = sop_text(s, ops[:3])
            best, lits = (f'{ops[0]}{body}' if len(s) == 1 and len(s[0]) == 1 else f'{ops[0]}({body})'), sum(len(c) for c in s)
        except TooBig:
            s, lits = None, float('inf')
            best = f'(a function of {len(m.support(f))} inputs with no sum of products under {MOST} products)'
    for g in ({f} if care == 1 else ({m.simplify(f, care)} | ({cover(m, s)} if s is not None else set()))):
        a = anf(m, g, terms=0 if lits == float('inf') else int(lits) + 1)     # longer than lits: never the best
        if a is not None:
            lits_a = sum(len(t) for t in a) + (1 if [] in a else 0)
            if lits_a < lits:
                best, lits = anf_text(a, (ops[0], ops[1], ops[3])), lits_a
    vs = m.support(f if care == 1 else m.simplify(f, care))
    if len(vs) <= 20:
        for x in vs:                               # x ^ (a sum of products): a target and what flips it
            try:
                c = sop(m, m.xor(f, m.var(x)), care, MOST)
            except TooBig:
                continue
            lits_x = 1 + sum(len(k) for k in c)
            if c and c != [{}] and lits_x < lits and not any(x in k for k in c):
                body = sop_text(c, ops[:3])
                best, lits = f'{x}{ops[3]}' + (f'({body})' if len(c) > 1 else body), lits_x
    return best


def solve(m, f: int, names: Sequence[str]) -> Tuple[List[Tuple[str, int]], int]:
    """f as substitutions and a residual: f = (x1 == g1) & (x2 == g2) & ... & h, where each g and h depend only on the
    variables not substituted. The variables are tried in the order of `names`: put first those you would rather see
    expressed through the others."""
    subst: List[Tuple[str, int]] = []
    h = f
    for x in names:
        if h in (0, 1):
            break
        h0, h1 = m.restrict(h, x, 0), m.restrict(h, x, 1)
        if h0 == h1 or m.and_(h0, h1) != 0:
            continue                               # x free, or not determined by the others
        h = m.or_(h0, h1)
        g = m.simplify(h1, h)
        subst = [(y, m.compose(gy, x, g)) for y, gy in subst]
        subst.append((x, g))
    return [(y, m.simplify(gy, h)) for y, gy in subst], h


def substitute(m, f: int, subst: Sequence[Tuple[str, int]]) -> int:
    for x, g in subst:
        f = m.compose(f, x, g)
    return f


def ident(name: str) -> str:
    """a Verilog identifier for a net or variable name"""
    s = re.sub(r'[^A-Za-z0-9_]', '_', name)
    return s if re.match(r'[A-Za-z_]', s) else '_' + s


def verilog(module: str, inputs: Sequence[str], outputs: Sequence[Tuple[str, int]], m, comment: str = '', care: int = 1) -> str:
    """a combinational module, ANSI style: module m (input a, b, output y); assign y = ...; endmodule"""
    ins = [ident(n) for n in inputs]
    outs = [ident(n) for n, _ in outputs]
    seen = {}
    for n, v in zip(list(inputs) + [n for n, _ in outputs], ins + outs):     # two signals on one port would be wrong
        if v in seen:                                                         # and still legal Verilog
            raise ValueError(f'module {module}: {seen[v]} and {n} would both be port {v}; give them different names')
        seen[v] = n
    lines = ['// ' + c for c in comment.splitlines()] if comment else []
    ports = ([f'input {", ".join(ins)}'] if ins else []) + ([f'output {", ".join(outs)}'] if outs else [])
    lines.append(f'module {ident(module)} ({", ".join(ports)});')         # no empty clause: (input , output y) is no Verilog
    for (n, f), o in zip(outputs, outs):
        lines.append(f'  assign {o} = {verilog_expr(m, f, care)};')
    lines.append('endmodule')
    return '\n'.join(lines) + '\n'


def verilog_expr(m, f: int, care: int = 1) -> str:
    expr = text(m, f, ('!', ' & ', ' | ', ' ^ '), care=care)
    if expr.startswith('(a function'):
        return f"1'bx /* {expr[1:-1]} */"
    for v in sorted(m.support(f), key=len, reverse=True):
        expr = re.sub(rf'(?<![A-Za-z0-9_.{{]){re.escape(v)}(?![A-Za-z0-9_.{{])', ident(v), expr)
    return "1'b" + expr if expr in ('0', '1') else expr
