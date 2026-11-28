![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/fpga/badge.svg)

# MicroCPU

A 4-bit accumulator CPU small enough for a Tiny Tapeout sky130 **micro tile** (a quarter of a
1x1 tile, with only `clk`, `rst_n`, `ui_in` and `uo_out`). The top module is
`tt_um_pettit_microcpu`.

- [Read the documentation for the project](docs/info.md): the instruction set and the bus cycle.

## In short

- A 4-bit accumulator, four 4-bit registers, carry and zero flags, and an 8-bit program
  counter: 30 flip-flops.
- 28 instructions: add and subtract with carry, AND, OR, XOR, compare, shifts through carry,
  register increment and decrement, five branches and a page jump.
- The program is outside the chip. While `clk` is low the outputs are the program counter and
  the inputs take the instruction at that address; while `clk` is high the outputs are an
  8-bit port, registers R1 and R0.
- 256 instructions of program space, as 16 pages of 16.

## Files

| Path | What |
|------|------|
| `src/tt_um_pettit_microcpu.v` | The CPU |
| `tools/microcpu.py` | Assembler and reference model: `python3 tools/microcpu.py test/fib.asm -r 300` |
| `test/` | cocotb bench: random instructions and `fib.asm` against the model (`make -B`, or `make -B GATES=yes` on the hardened netlist) |
| `harden/` | Local LibreLane harden: `make harden TAG=r1` |

## What is Tiny Tapeout?

Tiny Tapeout is an educational project that makes it easier and cheaper than ever to get
digital and analog designs manufactured on a real chip. To learn more, visit
https://tinytapeout.com.
