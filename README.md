# aasrc/walker

This repository contains walker, a static analysis program that reads an ngspice deck of adiabatic circuits and, without
simulating it, walks it tick by tick. walker:

* Separates the adiabatic circuits from the rest of the deck. walker is meant to skip static CMOS (logic, memory and
  bias networks), and it lists what it skipped. It recognizes CMOS by a heuristic, today a group of transistors whose
  channels reach only DC supplies, which may improve over time. A transistor's polarity comes from the type on its
  `.model` line (nmos or pmos), or from the name of a wrapper subcircuit `nFET` or `pFET`; when walker finds no
  `.model` line (one in a `.lib` it does not read), it goes by the model's name if that says n or p, and otherwise stops
  with an error (a `.model` line in a `.if` branch counts only when its branch is chosen). Besides transistors, it reads
  the voltage sources (the power clocks and supplies: DC, PWL with `r=` and `td=`, and PULSE). walker reads each
  source as one symbol a tick (rising, falling, high or low), from two samples a tick, for one period, and repeats
  that period. It stops with an error on a source that crosses half the supply more than once between two samples (a
  pulse within a tick), on one whose symbols change from one walked period to the next (a PULSE with a pulse count
  above 0, a PWL that ends; a count of 0 is no limit, as in ngspice), on a PULSE with a rise or fall time of 0 or none
  (ngspice then uses its time step, which walker does not read), on a source between two nodes that neither ground nor
  another source sets, and on the other transient forms, such as SIN; a source referenced to a DC source is read
  against ground, and a 0 V source is a wire. It takes a resistor of 100 Ω or less for a wire, its value divided by
  its own `m=`; it stops with an error on a resistor whose value it cannot evaluate or that has a parameter other than
  `m=`, `ac=` and `noisy=`, and on an instance `m=` of a subcircuit that does not declare `m` (ngspice then changes
  the devices inside in ways walker does not follow; declared, `m` is an ordinary parameter). Expressions and
  parameters are evaluated as ngspice 47 evaluates them where we have measured it (a sign binds looser than a power,
  powers group left to right, `&&` gives 0 or 1, a subcircuit sees its caller's parameters). walker ignores other
  elements (capacitors, behavioral sources, larger resistors). A subcircuit walked alone (`annotate`) has its ports
  for its only drivers: a wire or 0 V source that joins two ports, or any other source inside it, is reported as a
  problem of that subcircuit; a whole deck (`check`) reads them as above.

* Checks the adiabatic circuits for errors, aiming to give designers the information they need to repair as many of
  them as possible.

* Identifies the logic each subcircuit performs and writes it back into the ngspice file as logic equations, Verilog or
  both, in specially formatted comments.

It is written in Python 3 (3.8 or later) and needs no other packages. To see it work first, go to
[Getting started](#getting-started): its first command reads an AND gate's equation from its transistors.

Together, the 4LAL synthesizer ([aasrc/4LAL](https://github.com/aasrc/4LAL)) and walker form a self-check loop: the
synthesizer creates a circuit deck from a high-level specification, and walker extracts a high-level specification from
the deck. The check is whether the two specifications are the same (see "Closing the loop", below).

## Overview

Frank gave two rules for adiabatic circuits [Frank 2003]:

* Never turn a transistor on when there is a non-negligible voltage difference between its drain and source.

* Never turn a transistor off when a non-negligible current flows through it.

Blyton and Potter give a formal adiabatic transition relation for transistor networks, DSRT [Blyton 2026].

walker began as a program that traces conductive paths through a circuit to build binary decision diagrams (BDDs).
Violations of Frank's rules found during the tracing became errors. Standard algorithms convert BDDs into logic
equations.

So far, no particular adiabatic logic family (2LAL, S2LAL, etc.) has been mentioned: the tracing itself does not depend
on one, though it is limited to binary logic (because it uses BDDs). Besides the transistors and their starting values,
the tracing needs only the power clocks' waveforms, which walker reads from the deck's voltage sources and writes as
pictograms, one character per tick. 2LAL and 4LAL are powered by four power clocks, whose pictograms are `/-\_`,
`_/-\`, `\_/-` and `-\_/`; the reader should see enough geometric structure in the characters to recognize each
waveform. A separate document,
[Notation for reversible and adiabatic logic](https://github.com/aasrc/.github/blob/main/notation.md),
defines this notation rigorously; it has many other uses.

In each tick, a clock's driven value (`/` rising, `^` high, `\` falling, `v` low) passes through the channel of every
transistor that conducts, according to a transistor model built for the purpose. In a simplified version of the model, a
t-gate (two transistors) known to conduct carries the value to its other end, and a value arriving at a node goes on
through every conducting transistor connected to that node. In the full model, an nFET passes an n-drive and a pFET a
p-drive, and a node reached by both has a full drive: a low level needs an n-drive, a high level a p-drive, and a ramp
both. So an nFET and a pFET in parallel paths add up to a full drive even when they are not one t-gate, and a lone
transistor where a t-gate belongs is weak drive, which walker reports (one of the ways the self-test damages a circuit).

That the tracing needs no knowledge of the circuit family should not be a surprise: after all, ngspice finds all the
voltages in a circuit without knowing its family. What walker needs to know about a family comes from a family module;
this release has one, `family_2lal.py`, for 2LAL and 4LAL. It says which rails form a line, which lines carry data, and
what each line's value is pulse by pulse, so that walker can write the logic as equations, and it sets up the
environment in which a cell of a library is walked alone (its clocks, and which of its nodes may hold charge).

Since our objective was a design tool, we extended Frank's rules to identify design errors according to a model of how
designers err, such as by leaving out transistors or t-gates. The additional rules also localize errors, so that the
algorithm can go on to find others. These extensions inherently tie this part of the algorithm to particular circuit
families. The self-test damages the library's testbenches one transistor at a time, thousands of circuits in all, and
walker reports every one (Getting started, item 4).

Frank's rules judge each transistor at the moment it switches. A transistor that turns off with no current flowing
breaks neither rule, yet it can leave the node behind it isolated, holding charge at a level its supply has since left.
In 2LAL every output is left this way for a while, which is fine if a path later returns the charge to its supply
adiabatically. The charge is stranded when that does not happen: when a transistor later joins the node to a supply at a
different level, energy is lost, at a place and time far from where the charge was left. walker reports the loss where
it happens (a jump, or charge shared with another node), with the input words in which it happens, and the node's
pictogram shows where its charge was left. walker reports where and when, not how many joules: it knows no capacitances.
Whether a loss is acceptable is the designer's decision: a deck's `* LOSS: regex ...` line names the nodes where the
designer accepts a loss, and a report on those nodes alone is then a warning (`walker.py check` and `equations` read
these lines; `annotate`, which walks each cell in an environment of its own, does not). Everywhere else it is an error.
walker does not make that decision itself, because a damaged circuit loses charge in the same way: in the damage tests,
accepting every node between transistors in series would have let damaged circuits pass. A series AND whose middle node
is not carried and decomputed, kept in the 4LAL library as L4_ANDZ, is an example (Getting started, item 1). It is the
series AND as Zulehner et al. count it [Zulehner 2019]; their Example 1 adds a second output, Y2 = A, which removes the
problem. In Frank's form, where that middle value is carried and decomputed later, the same AND is valid.

walker is designed to accommodate legitimate circuits at the boundary of adiabatic behavior, such as circuits with
stranded charge. A computer also needs circuitry that is not adiabatic, such as non-reversible memory. walker skips
static CMOS, memory included (recognized by the heuristic above), lists what it skipped, and notes each place where a
skipped node drives a transistor of the adiabatic circuit, since it cannot see that value. A circuit may start from a
simple reset in place of `.ic` lines: a reset signal and its complement, released once power is stable, turn on
transistors that tie each node to the level it starts at. walker reads the starting values from those transistors, and
once the reset is released they take no further part.

Because of the kinds of likely design errors and the additional rules described above, walker works from rule sets tied
to particular circuit families and other choices. This repository covers only 2LAL and 4LAL. Readers who need another
logic family, or rules of their own, can contact the authors at Zettaflops LLC (contact details on the
[aasrc organization page](https://github.com/aasrc)).

### Closing the loop

The 4LAL synthesizer reads a circuit's function as a BLIF netlist and writes a deck of transistors; walker reads the
transistors and writes the function back, as equations and Verilog. The two descriptions are in different languages, so
the loop compares the functions they define, not their text. `tools/compare_blif.py` turns both into binary decision
diagrams over the same inputs, in which equal functions are the same diagram, so the comparison covers every input word
at once. With `--yosys` it also has Yosys, an independent and widely used open-source tool, read the BLIF and the text
of walker's module and prove the same equality with its SAT solver. For o64 at all five depths (2 to 6 t-gates in
series) and for the 74181, walker's function is the BLIF's
(Getting started, items 2 and 3). There, walker walks one word (`--words 1`): the comparison covers every value of that
word's inputs, not what an earlier word might leave behind, and the Verilog says so, as do `compare_blif.py`,
`compare_v.py` and `check74181.py` in a note. The loop is
closed for logic. It is not closed for timing, which walker reports
(inputs at tick 0, outputs at tick n) but a BLIF does not state.

[Frank 2003] M. P. Frank, "Common Mistakes in Adiabatic Logic Design and How to Avoid Them," *Proc. Int'l Conf. on
Embedded Systems and Applications (ESA '03)*, CSREA Press, June 2003, pp. 216–222.

[Blyton 2026] H. Blyton, H. Potter, "Discrete Semantics for Reversible Transistor Network Verification," in C. Aubert,
L. Roversi (eds.), *Reversible Computation (RC 2026)*, LNCS 16626, Springer, 2026, pp. 112–129,
doi:10.1007/978-3-032-30839-9_6.

[Anantharam 2004] V. Anantharam, M. He, K. Natarajan, H. Xie, M. P. Frank, "Driving Fully-Adiabatic Logic Circuits Using
Custom High-Q MEMS Resonators," *Proc. ESA/VLSI 2004*, pp. 5–11.

[Zulehner 2019] A. Zulehner, M. P. Frank, R. Wille, "Design Automation for Adiabatic Circuits," *Proc. 24th Asia and
South Pacific Design Automation Conference (ASP-DAC 2019)*, pp. 531–536, doi:10.1145/3287624.3287673; arXiv:1809.02421.

## Getting started

Each step runs a few commands and says what to look for in their output. Commands are run from the repository's top
folder; what they write goes to `out/`. Step 1 needs nothing else. Steps 2 to 4 use a clone of
[aasrc/4LAL](https://github.com/aasrc/4LAL) beside this one, as `../4LAL`; this release was checked with its commit
`484f4f0`, and an older clone makes the self-test report `cir/4L.cir` as differing from its copy there. Two of their
comparisons also need a benchmark's BLIF in that clone: `benchmarks/blif/o64.blif` from its `python
tools/fetch_bench.py` (which needs `pip install py7zr`), and `benchmarks/blif/ti74181.blif` from its `python
tools/make_ti74181.py` (which needs `pip install yowasp-yosys`). The same Yosys gives `compare_blif.py --yosys` a
second, independent proof of each comparison (a Yosys of your own on the PATH, `yosys`, also serves). walker itself,
step 1, the 74181 data-sheet check and the self-test need neither. The times given below were measured on the author's
machine; on another they may be several times longer.

1. **The 4LAL library.** `cir/4L.cir` is aasrc/4LAL's cell library (its AND and OR cells in Frank's form; L4_FRED1 is
   built otherwise, as its comment says), copied here as it is. First one clean cell, then the whole library, which
   keeps two counterexamples and so ends with exit status 1 by design:

   ```sh
   python walker.py annotate cir/4L.cir --cells "^L4_ANDC$" --equations --verilog
   python walker.py annotate cir/4L.cir --equations --verilog
   ```

   The first prints `L4_ANDC ok ... yo = ai&bi` and ends with exit status 0. In walker's names, a final `i` marks an
   input (`ai`), a final `o` an output (`yo`), and `requires` a condition the inputs must meet.

   walker walks each of the library's 17 cells by itself, as a block of IP, and prints a result per cell: whether it is
   clean, how long it took, and its equations. It writes `out/4L.cir`, the library with a comment block above each
   `.SUBCKT` line, and `out/4L.v`, the cells as Verilog modules. Look for:
   * `L4_ANDC ok ... yo = ai&bi` and `L4_PERES1 ok ... bo = ai ^ bi   co = ci ^ ai&bi`: each cell gives its function, read
     from its transistors.
   * `L4_ANDU ... requires yi = ai&bi`: an uncompute cell works only when its inputs are consistent, and walker says how.
   * `L4_ANDZ interference` and `L4_ANDZU input fixed`: a series AND whose middle node is not carried and decomputed,
     which 4L.cir keeps as a counterexample. The paper that describes 2LAL's gates says of this AND that "its internal
     node must be explicitly recognized as an extra output to maintain reversibility" [Anantharam 2004, Fig. 2(e)], and
     Zulehner et al.'s Example 1 gives it that output, Y2 = A [Zulehner 2019]. L4_ANDZ leaves it out, so its middle node
     strands charge, which costs energy, and one word can disturb the next. 4L.cir's own AND, L4_ANDC, is in Frank's
     form: its middle node is a's carried copy, a line of its own (Frank's saved intermediate value; in our terms, a
     line that a's t-gate sets and the next stage returns to rest), so nothing is stranded. For L4_ANDZ, walker gives
     the words where charge is stranded and the errors (charge sharing, a jump). These two cells make the command end
     with exit status 1, as does any cell that walker could not walk, or a `--cells` that matches no cell (which writes
     no file).
   * in `out/4L.v`, a comment above each module that is the cell's function only under conditions (a requirement on
     the inputs, interference between words, or `--words 1`, which walks one word): a reader of the .v file alone sees
     them too.
   * `out/4L.cir` differs from `cir/4L.cir` only by the comment blocks between `* walker >>>` and `* walker <<<`; walker
     checks that removing them gives back the library byte for byte. A block reads:

     ```
     * walker >>> generated by walker.py annotate; replaced on the next run
     * L4_ANDC: inputs at tick 0; outputs at tick 1; stateless
     *   ao = ai;  bo = bi;  yo = ai & bi
     * module L4_ANDC (input ai, bi, output ao, bo, yo);
     ...
     * walker <<<
     ```

     *stateless* means that walker gave the next word's inputs variables too, and found that each word's outputs depend
     on that word's inputs only.

2. **The 74181.** `cir/TI74181_IP.cir` is the 74181 ALU as one subcircuit: the forward half of aasrc/4LAL's ring
   `benchmarks/W4_TI74181_K5` (22 gates and 98 buffers, 3,520 transistors), cut out by `tools/cutring.py`.

   ```sh
   python walker.py annotate cir/TI74181_IP.cir --equations --verilog --words 1
   python tools/compare_blif.py out/TI74181_IP.v ../4LAL/benchmarks/blif/ti74181.blif --yosys
   python tools/check74181.py out/TI74181_IP.v
   ```

   walker walks each of the 22 gates, then the whole block (about 10 seconds). `--words 1` gives variables to one input
   word only: the equations are the same, at a fraction of the cost, but walker does not check whether the block keeps
   state. Look for:
   * the gates' lines, such as `W_GX ok ... yo = f0i | f1i | f2i | f3i`: each gate's function of its own inputs.
   * `TI74181 ok`, and in `out/TI74181_IP.cir` the block's comment: `inputs at tick 0; outputs at tick 5; ... in a box of
     36 empty registers`. The deck's outputs leave at tick 4, and some lines are needed a tick later by the last gates, so
     walker places the block in a bounding box of empty register stages that carries every output to tick 5. The box is
     part of the analysis, not of the circuit: the 74181 itself has no such registers.
   * the equations of the 74181's outputs in terms of its 14 inputs, such as `xo = a0i & !b0i & s2i | a0i & b0i & s3i |
     ...`. Equations longer than 200 characters (including A=B, CN4B, F1-F3 and Y) are written only to
     `out/TI74181_IP.v`. Each equals
     the 74181's data sheet on all 16,384 input words: `check74181.py` prints `all eight the same`.
   * `compare_blif.py`'s report, `8 BLIF outputs: 8 the same function`: the .v that walker read from the transistors and
     the BLIF that the synthesizer started from define the same eight functions (F0 = f0o, ..., AEB = aebo). The other 28
     outputs of the module (the inputs carried through, intermediate lines) are not in the BLIF and are not compared.
     Then `Yosys (yowasp-yosys): 8 outputs PROVED the same for every input word`: Yosys proved the same eight
     equalities by itself, from the files in `out/TI74181_IP_yosys/` (`proof.ys` is its script, `proof.log` its
     transcript, containing `SAT proof finished - no model found: SUCCESS!`).

3. **o64, five ways.** aasrc/4LAL builds the benchmark o64 five times, with at most 2, 3, 4, 5 and 6 t-gates in series
   (`benchmarks/W4_O64_K2` ... `W4_O64_K6`; their schematics side by side are its `benchmarks/depth/o64_K2-6.png`). The
   five circuits differ in gates, layers and size, but compute the same function. `cir/O64_K2_IP.cir` ... `O64_K6_IP.cir`
   are their forward halves.

   ```sh
   python walker.py annotate cir/O64_K2_IP.cir --equations --verilog --words 1
   python walker.py annotate cir/O64_K3_IP.cir --equations --verilog --words 1
   python walker.py annotate cir/O64_K4_IP.cir --equations --verilog --words 1
   python walker.py annotate cir/O64_K5_IP.cir --equations --verilog --words 1
   python walker.py annotate cir/O64_K6_IP.cir --equations --verilog --words 1
   python tools/compare_v.py "out/O64_K*_IP.v" --module "O64_K." --outputs "o0o|i[0-9]+o" --files 5 --compared 131
   python tools/compare_blif.py out/O64_K2_IP.v ../4LAL/benchmarks/blif/o64.blif --yosys
   ```

   Look for:
   * each block's comment in `out/O64_K<n>_IP.cir`: from K2 to K6 the boxes end at tick 9, 7, 5, 5 and 4, with 259, 210,
     178, 171 and 164 empty registers (the decks' own outputs leave a tick earlier, as in the 74181).
   * `compare_v.py`'s report, `131 compared: 131 the same`: o64's one output is the same function in all five,
     `o0o = i0i & i129i | i1i & i65i | i2i & i66i | ...`, the OR of 65 products of two inputs, and so are the 130 inputs
     carried along. Each circuit also brings out intermediate lines of its own for its reverse half (`newn134o`, ...:
     128 in K2, 33 in K6), which are not compared: the same name is a different line in each.
   * `compare_blif.py`'s report, `1 BLIF output: 1 the same function`: o0o is the function of o64's BLIF, `o_0_`. Since
     the five circuits' o0o are the same, one comparison covers all five.
   * the time: the walk of the whole block takes from about 60 seconds (K2, 34,024 transistors) to about 20 (K6, 11,128),
     and the five commands about four and a half minutes in all (on the machine these were measured on; a review on
     another took 11 minutes).

   o64's products pair input k with input k+64 (and input 0 with input 129). A binary decision diagram, which walker
   uses to hold every input word at once, stays small when each pair sits together in its order of variables (or when
   only a few pairs are open at any point of the order); with all of the first 65 inputs ahead of the rest it would need
   about 2^64 nodes. walker orders the variables as a depth-first search from the outputs through the transistors
   meets them, which keeps each pair together (`* walker: ... order=ports` asks for the ports' order instead; reports
   and Verilog list the inputs in port order either way). `compare_blif.py` orders its variables the same way, from
   the BLIF.

4. **Damaged circuits.** The self-test walks the 4LAL library's testbenches, then damages them one transistor at a time
   and checks that walker reports each damaged circuit.

   ```sh
   python selftest.py ../4LAL --quick
   ```

   Look for, under `3. damaged circuits`:
   * `UT_4L_CNOT.cir  removed  272 of 272 reported`: each of the testbench's 272 transistors left out in turn, and an
     error reported every time.
   * `UT_4L_CNOT.cir  gate on the other rail  272 of 272 reported`: each transistor's gate moved to its line's other rail
     (T to C, or C to T), the wiring slip a designer is likely to make, and again an error every time.
   * without `--quick` (about 13 minutes) the self-test also damages UT_4L_HA.cir and UT_W4_AO22.cir: 2,480 damaged
     circuits in all, every one reported.
   * under `5. a declared bounded loss`, `yes`: a small circuit that leaves charge on a node and loses it a period later
     is reported as an error, and as a warning once the node is declared with `* LOSS:`.
   * the last line, `selftest: ok`. A damaged circuit that walker does not report makes it `FAILED`.

## Tools

The folder `tools/` holds five programs that work with walker's output or its notation. Each prints its usage with `-h`.

**compare_blif.py: is walker's function the one the circuit was made from?**

```sh
python tools/compare_blif.py VERILOG BLIF [--module REGEX] [--max-nodes N] [--yosys]
```

* `VERILOG` is the `.v` file that `walker.py annotate ... --verilog` wrote, and `BLIF` the combinational BLIF the
  circuit was synthesized from (one `.model` of `.names`). Anything else is refused: latches and other directives,
  `.exdc` (don't cares: the function would not be the cover's), a net that two `.names` drive, a net that is neither an
  input nor driven, and a loop.
* The module compared is the one whose outputs include every BLIF output; give `--module` when several do, or to pick
  one by name.
* Names are matched after folding case and dropping underscores, with walker's role suffix taken off: the BLIF's `i_5_`
  is the module's `i5i`, `o_0_` is `o0o`, `CNb` is `cnbi`, `AEB` is `aebo`. Two names on one side that fold to the
  same name (`y_1` and `y1`) are refused, since the match would be ambiguous. A module input with no BLIF input of its
  name is a variable of its own, never one of the BLIF's: a module with inputs `cii` and `ci`, compared with a BLIF whose
  input is `ci`, matches `cii` to it and keeps `ci` apart.
* The report gives each BLIF output as `the same`, `DIFFERENT` (with the inputs that decide one word on which the two
  disagree, or `on every input word` when they disagree on all), or `not
  compared` (no assign in the module, or one that walker wrote as `1'bx` because the function was too large to print).
  Outputs of the module that the BLIF lacks are counted, not compared.
* It reads modules as walker writes them: one-bit ports declared in the header (`input a, b, output y`) and a body of
  assign statements over the module's inputs with `! ~ & ^ |`, parentheses and `1'b0`/`1'b1`. It refuses what it
  recognizes as otherwise: a vector port, a body with anything but assign statements, an output assigned twice (two
  drivers, which Verilog resolves to `x` where they differ), a right-hand side that reads anything but an input of the
  module or uses another operator (`+`, `>>`, `?:`, and two-character ones such as `^~` and `&&`, read as one token
  as Verilog reads them), a statement with no `;` before `endmodule`, two modules of one name, compiler directives such
  as `` `ifdef ``, strings, and text outside the modules. Comments are removed in one pass from the left, as Verilog removes them (a `/*`
  inside a `//` comment is part of that comment). `compare_v.py` and `check74181.py` read
  modules the same way. Give them walker's own files: they do not read Verilog in general.
* The exit status is 0 when every BLIF output is the same function, and 1 otherwise, so the tool can end a script.
* "The same" is a statement about the assignments walker wrote. When walker wrote the module with conditions (the
  `// walker:` comment above it: requirements on the inputs, words that interfere, state, or only one word walked), the
  report repeats them in a note: the assignments are the circuit only under those conditions, and a proof of the
  assignments does not remove them.
* Both descriptions become BDDs with the variables ordered from the BLIF, by a depth-first search from its outputs.
  `--max-nodes` (default 5,000,000) stops a run whose diagrams grow too large for memory.
* `--yosys` proves the compared outputs a second way, with Yosys (`yosys` or `yowasp-yosys` on the PATH). It writes, in
  a folder beside the `.v` (`out/TI74181_IP_yosys/`): `ref.blif`, a copy of the BLIF; `walker.v`, the `.v` file with
  everything but the module's header and the compared outputs' assign statements blanked (and blanks left at the ends of
  lines dropped), those kept character for character, comments and their spaces included, so that Yosys reads the
  module's own text, not compare_blif.py's reading of it (the blanking keeps out the intermediate lines, whose
  assignments can be too long for yowasp-yosys to parse); `miter.v`, a module that joins walker's module and the BLIF
  input to input by the same name matching and raises `trigger` when any compared output differs; and `proof.ys`, which
  has Yosys's SAT solver prove `trigger` always 0. The report says `PROVED the same for every input word` or `NOT
  proved`, and the exit status is 1 unless both proofs agree that every output is the same. Yosys judges every compared
  output itself, those the diagrams found different included: changing one `&` to `|` in `f0o` gives `DIFFERENT` from
  the diagrams, and `NOT proved` from Yosys (whose `proof.log` has `model found: FAIL!`).
* yowasp-yosys runs Yosys in WebAssembly, which needs to open the proof folder. Where a sandbox forbids that, Yosys stops
  at startup (`failed to add preopen dir`); compare_blif.py shows its message and exits 1. Run it with ordinary access to
  the folder.

To check another of aasrc/4LAL's rings, cut its forward half out, annotate it, and compare. For example, the 74181
built with at most 4 t-gates in series (about 15 seconds; `8 BLIF outputs: 8 the same function`):

```sh
python tools/cutring.py ../4LAL/benchmarks/W4_TI74181_K4/W4_TI74181_K4.cir cir/TI74181_K4_IP.cir TI74181_K4
python walker.py annotate cir/TI74181_K4_IP.cir --equations --verilog --words 1
python tools/compare_blif.py out/TI74181_K4_IP.v ../4LAL/benchmarks/blif/ti74181.blif
```

So far this has been run on the 74181 (K4 and K5) and o64 (K2 to K6). Larger rings take much longer: c880's walk of the
whole block did not finish in 25 minutes.

**compare_v.py: is the same module the same function in several .v files?** It compares the assign statements of one
module across files as text. Walker prints each function from its binary decision diagram, so two circuits that compute
the same function, read in the same variable order, give the same text, as the five o64 depths do; a different order
can print the same function differently.

```sh
python tools/compare_v.py "out/O64_K*_IP.v" --module "O64_K." --outputs "o0o|i[0-9]+o" --files 5 --compared 131
```

`--module` picks the module in each file (a regular expression), and `--outputs` the outputs to compare, leaving out a
circuit's own intermediate lines, which may share names with another's. The exit status is 0 only when at least two
files were read (a file named two ways, or a hard link to it, counts once), at least one output was compared, and every compared output is
written the same; `--files` and
`--compared` also require those counts, so that a pattern that misses a file, or an `--outputs` that matches nothing,
fails. An output written as `1'bx` (too large to print) cannot be compared and fails the check. Since the reader takes
only right-hand sides over the module's own inputs, written the same means the same function of the inputs of those
names; written differently need not mean a different function, so for a verdict on function use `compare_blif.py`.

**cutring.py: a benchmark ring's forward half as one subcircuit.** It made `cir/TI74181_IP.cir` and
`cir/O64_K2_IP.cir` ... `O64_K6_IP.cir`. It reads the rings aasrc/4LAL writes, names in any case as SPICE reads them,
drops inline comments (`$` or `;` after a space), and stops on a line in the ring it does not read (anything but
instances, `.ic` and capacitors) and on an instance of anything but a gate the ring defines (`W_...`) or a 4L.cir cell:

```sh
python tools/cutring.py RING.cir OUT.cir NAME
```

**check74181.py: is the 74181 that walker read the one on the data sheet?** It writes the 74181's outputs from the data
sheet's function table (active-high data: 16 logic functions for M = 1, 16 arithmetic ones for M = 0, with the carry
active low) and compares each of walker's eight equations with them on all 16,384 input words at once. A difference is
reported with one input word. `--blif FILE` checks a BLIF of the 74181 instead; its inputs and outputs must be the
74181's 14 and 8, one to one, or it is refused before anything is evaluated.

```sh
python tools/check74181.py out/TI74181_IP.v
```

**pictogram.py: a waveform's digit code and its pictogram.** It converts either way, by the rules of the notation
document: `0545259505452595` is `/-^-\_v_/-^-\_v_`, the S2LAL power clock P0 over two periods. In Git Bash, quote a
pictogram and run it as `MSYS_NO_PATHCONV=1 python ...`, or one that starts with `/` is taken for a path.

```sh
python tools/pictogram.py 0545259505452595
python tools/pictogram.py --check
```

## Contents

1. [Overview](#overview). Frank's rules and the rules walker adds to locate design errors; stranded charge; what walker
   skips (static CMOS) and what it reports at the boundary; [closing the loop](#closing-the-loop) with the 4LAL
   synthesizer.
2. [Getting started](#getting-started). Four steps: the 4LAL cell library, the 74181, o64 built with 2
   to 6 t-gates in series, and the self-test's damaged circuits.
3. [Tools](#tools). Comparing walker's Verilog with the BLIF a circuit was made from, or with the 74181's data sheet;
   comparing one module across files; cutting a benchmark ring's forward half out for walker; converting between a
   waveform's digit code and its pictogram.
4. [Notation](https://github.com/aasrc/.github/blob/main/notation.md), shared by the aasrc
   repositories: the waveform pictograms and the forms of equations used here and in aasrc/4LAL.
5. [Repository layout](#repository-layout)
6. [License](#license)

## Repository layout

One folder of Python modules, with the decks for Getting started in `cir/`.

```
README.md        this file: what walker does, getting started, tools
AGENTS.md        for AI coding assistants: what to check before a change or a claim
LICENSE, NOTICE  Apache License 2.0; credits, the files copied from aasrc/4LAL, and each derived deck's source
walker.py        the command: walker.py check | equations | annotate (each prints its options with -h)
spice.py         reads an ngspice deck: transistors, power clocks and starting values
walk.py          the walk of one input word, transistor by transistor and tick by tick, with the rules it checks;
                 the static-CMOS skip
symbolic.py      the same walk on every input word at once, with BDDs
bdd.py           binary decision diagrams, small and with no dependencies
logic.py         functions written as equations and as Verilog
ip.py            a subcircuit walked alone, as a block of IP: its equations, its requirements, whether it keeps state
annotate.py      a library's equations and Verilog written into a copy of it, as comments
family_2lal.py   the family module for 2LAL and 4LAL (see Overview); decks of other families, S2LAL for example,
                 may give error messages or results that mean nothing
selftest.py      the self-test against aasrc/4LAL's decks, damaged circuits included (Getting started, item 4)
cir/             the decks Getting started walks: aasrc/4LAL's lib/4L.cir and common/2L.cir, copied as they are;
                 4L_conventions.txt, the port roles of the cells whose names do not follow 4L.cir's convention;
                 the forward halves of the 74181 and o64 rings, cut out by tools/cutring.py
tools/           compare_blif.py, check74181.py, compare_v.py, cutring.py, pictogram.py (see Tools)
out/             what the commands write (created when needed; not part of the repository)
```

## License

Apache License 2.0: see [LICENSE](LICENSE). [NOTICE](NOTICE) lists the files copied from aasrc/4LAL, and for each
derived benchmark deck its source and the source's terms: the license covers our work in the decks, not the benchmark
functions themselves.
