"""bdd.py -- reduced ordered binary decision diagrams, small and dependency-free.

A function is an int: 0 and 1 are the constants, and every other int names a node (variable, low child, high child) in this
manager. Equal functions are equal ints, so comparing functions is comparing ints.

    m = Manager(['a', 'b', 'c'])
    f = m.xor(m.var('a'), m.and_(m.var('b'), m.var('c')))
    m.value(f, {'a': 1, 'b': 0, 'c': 1})      # 1

Copyright 2026 Zettaflops LLC. Licensed under the Apache License, Version 2.0 (see LICENSE and NOTICE).
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional, Sequence


class Manager:
    def __init__(self, names: Sequence[str] = ()):
        self.names: List[str] = []
        self.index: Dict[str, int] = {}
        self.level = [1 << 30, 1 << 30]           # the variable index of each node; constants sit below every variable
        self.lo, self.hi = [0, 1], [0, 1]
        self.unique: Dict[tuple, int] = {}
        self.memo: Dict[tuple, int] = {}
        for n in names:
            self.add(n)

    def add(self, name: str) -> int:
        """a new variable, ordered after those that exist; returns its function"""
        if name in self.index:
            return self.var(name)
        self.index[name] = len(self.names)
        self.names.append(name)
        return self.var(name)

    def var(self, name: str) -> int:
        return self.node(self.index[name], 0, 1)

    def node(self, v: int, lo: int, hi: int) -> int:
        if lo == hi:
            return lo
        k = (v, lo, hi)
        r = self.unique.get(k)
        if r is None:
            r = self.unique[k] = len(self.level)
            self.level.append(v)
            self.lo.append(lo)
            self.hi.append(hi)
        return r

    def ite(self, f: int, g: int, h: int) -> int:
        """if f then g else h"""
        if f == 1:
            return g
        if f == 0:
            return h
        if g == h:
            return g
        if g == 1 and h == 0:
            return f
        k = (f, g, h)
        r = self.memo.get(k)
        if r is not None:
            return r
        v = min(self.level[f], self.level[g], self.level[h])
        f0, f1 = self._cof(f, v)
        g0, g1 = self._cof(g, v)
        h0, h1 = self._cof(h, v)
        r = self.node(v, self.ite(f0, g0, h0), self.ite(f1, g1, h1))
        self.memo[k] = r
        return r

    def _cof(self, f, v):
        return (self.lo[f], self.hi[f]) if self.level[f] == v else (f, f)

    def not_(self, f: int) -> int:
        return self.ite(f, 0, 1)

    def and_(self, f: int, g: int) -> int:
        if f == 0 or g == 0:
            return 0
        if f == 1:
            return g
        if g == 1 or f == g:
            return f
        return self.ite(f, g, 0) if f < g else self.ite(g, f, 0)

    def or_(self, f: int, g: int) -> int:
        if f == 1 or g == 1:
            return 1
        if f == 0:
            return g
        if g == 0 or f == g:
            return f
        return self.ite(f, 1, g) if f < g else self.ite(g, 1, f)

    def xor(self, f: int, g: int) -> int:
        return self.ite(f, self.not_(g), g)

    def any(self, fs: Iterable[int]) -> int:
        r = 0
        for f in fs:
            r = self.or_(r, f)
        return r

    def all(self, fs: Iterable[int]) -> int:
        r = 1
        for f in fs:
            r = self.and_(r, f)
            if r == 0:
                return 0
        return r

    def value(self, f: int, bits: Dict[str, int]) -> int:
        """f at an assignment (variables missing from bits are 0)"""
        while f > 1:
            f = self.hi[f] if bits.get(self.names[self.level[f]], 0) else self.lo[f]
        return f

    def one(self, f: int) -> Optional[Dict[str, int]]:
        """an assignment that makes f 1 (variables it does not depend on left out), or None if f is 0"""
        if f == 0:
            return None
        out = {}
        while f > 1:
            n = self.names[self.level[f]]
            if self.lo[f] != 0:
                out[n], f = 0, self.lo[f]
            else:
                out[n], f = 1, self.hi[f]
        return out

    def support(self, f: int) -> List[str]:
        seen, vs, stack = set(), set(), [f]
        while stack:
            g = stack.pop()
            if g <= 1 or g in seen:
                continue
            seen.add(g)
            vs.add(self.level[g])
            stack += [self.lo[g], self.hi[g]]
        return [self.names[v] for v in sorted(vs)]

    def count(self, f: int, names: Optional[Sequence[str]] = None) -> int:
        """the number of assignments to names (all variables by default) that make f 1"""
        names = list(names if names is not None else self.names)
        idx = sorted(self.index[n] for n in names)
        pos = {v: i for i, v in enumerate(idx)}
        memo = {}

        def go(g, i):                       # assignments to idx[i:] that make g 1
            if g <= 1:
                return g << (len(idx) - i)
            k = (g, i)
            if k in memo:
                return memo[k]
            j = pos[self.level[g]]
            r = (go(self.lo[g], j + 1) + go(self.hi[g], j + 1)) << (j - i)
            memo[k] = r
            return r
        return go(f, 0)

    def cube(self, bits: Dict[str, int]) -> int:
        """the function that is 1 exactly at this partial assignment"""
        r = 1
        for n, b in bits.items():
            v = self.var(n)
            r = self.and_(r, v if b else self.not_(v))
        return r

    def size(self) -> int:
        return len(self.level)

    def restrict(self, f: int, name: str, b: int) -> int:
        """f with the variable `name` set to b"""
        v, memo = self.index[name], {}

        def go(g):
            if g <= 1 or self.level[g] > v:
                return g
            if self.level[g] == v:
                return self.hi[g] if b else self.lo[g]
            r = memo.get(g)
            if r is None:
                r = memo[g] = self.node(self.level[g], go(self.lo[g]), go(self.hi[g]))
            return r
        return go(f)

    def compose(self, f: int, name: str, g: int) -> int:
        """f with the function g in place of the variable `name`"""
        return self.ite(g, self.restrict(f, name, 1), self.restrict(f, name, 0))

    def exists(self, f: int, names: Iterable[str]) -> int:
        """f with the variables `names` quantified away: 1 where some assignment to them makes f 1"""
        vs = {self.index[n] for n in names}
        memo = {}

        def go(g):
            if g <= 1:
                return g
            r = memo.get(g)
            if r is None:
                lo, hi = go(self.lo[g]), go(self.hi[g])
                r = self.or_(lo, hi) if self.level[g] in vs else self.node(self.level[g], lo, hi)
                memo[g] = r
            return r
        return go(f)

    def simplify(self, f: int, care: int) -> int:
        """a function equal to f wherever care is 1, usually smaller (Coudert and Madre's restrict)"""
        memo = {}

        def go(f, c):
            if c == 1 or f <= 1 or c == 0:
                return f
            k = (f, c)
            r = memo.get(k)
            if r is not None:
                return r
            vf, vc = self.level[f], self.level[c]
            if vc < vf:
                r = go(f, self.or_(self.lo[c], self.hi[c]))
            else:
                f0, f1 = self.lo[f], self.hi[f]
                c0, c1 = self._cof(c, vf)
                if c0 == 0:
                    r = go(f1, c1)
                elif c1 == 0:
                    r = go(f0, c0)
                else:
                    r = self.node(vf, go(f0, c0), go(f1, c1))
            memo[k] = r
            return r
        return go(f, care)
