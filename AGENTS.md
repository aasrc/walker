# AGENTS.md

Guidance for AI coding assistants (Claude Code, Codex, Cursor and the like) and the people who work with them. README.md is
for people; this file is the short list of what an assistant needs so that its changes are correct and its claims checked.

## What this repository is

walker reads an ngspice deck of 2LAL or 4LAL circuits and, without simulating it, walks it tick by tick: it reports where
the circuit breaks the adiabatic rules and writes out the logic it computes, as equations and Verilog. README.md's
Overview defines its terms; the waveform pictograms and equations follow the
[notation](https://github.com/aasrc/.github/blob/main/notation.md) the aasrc repositories share. README.md's Getting
started is a good first exercise: its first command needs nothing but Python 3.8 or later.

## Check before you claim

* `python selftest.py ../4LAL --quick` must end with `selftest: ok` before and after any change to walker's modules. It
  needs a clone of [aasrc/4LAL](https://github.com/aasrc/4LAL) beside this one; without `--quick` it damages 2,480
  circuits and takes about 13 minutes.
* walker refuses what it does not fully read, with a message saying why. When a deck is refused, do not widen the reader
  to accept it until you have run the construct in ngspice and seen what ngspice does with it; then read it the same
  way, or keep refusing it with a better message. README.md's Overview lists what walker reads and what it refuses;
  keep that list true.
* `tools/compare_blif.py` compares walker's Verilog with a BLIF by BDDs, and with `--yosys` has Yosys prove the same
  comparison independently. Say which of the two was run when you report a result.
* walker's results mean something for 2LAL and 4LAL only (family_2lal.py). On a deck of another family it may report
  errors or equations that mean nothing; do not quote them.
* The times in README.md were measured on the author's machine; give your own measurement, or none.

## Files

* walker itself uses only Python's standard library; keep it so. The tools that use Yosys say so.
* Decks (`*.cir`) are CRLF. Read and write them with `newline=''`.
* `cir/4L.cir` and `cir/2L.cir` are copies of aasrc/4LAL's, and the self-test compares them with the clone: change them
  there, not here. The `cir/*_IP.cir` decks are written by `tools/cutring.py` from aasrc/4LAL's rings: regenerate them
  rather than edit them.
* What the commands write goes to `out/`, which is not part of the repository.
