![](../../workflows/gds/badge.svg) ![](../../workflows/docs/badge.svg) ![](../../workflows/test/badge.svg) ![](../../workflows/fpga/badge.svg)

# MicroCPU

A bit-serial 4-bit accumulator CPU small enough for a Tiny Tapeout sky130 **micro tile** (a
quarter of a 1x1 tile, with only `clk`, `rst_n`, `ui_in` and `uo_out`). The top module is
`tt_um_pettit_microcpu`.

- [Read the documentation for the project](docs/info.md): the instruction set and the host's side of the bus.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/block_diagram_dark.png">
  <source media="(prefers-color-scheme: light)" srcset="docs/block_diagram.png">
  <img alt="Block diagram" src="docs/block_diagram.png" width="640">
</picture>

## In short

- A 4-bit accumulator, four 4-bit registers, carry and zero flags, and a 12-bit program
  counter: 4096 words of program.
- 28 instructions: add and subtract with carry, AND, OR, XOR, compare, shifts through carry,
  register increment and decrement, an input instruction, four page branches and a
  conditional jump to any address.
- Bit-serial: an instruction takes four clocks, and every register rotates as it runs, so no
  flip-flop needs a hold mux. 40 flip-flops and a one-bit ALU.
- The program is outside the chip. A host reads the program counter from the outputs and
  presents each word on the inputs; registers R1 and R0 are an 8-bit output port.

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
