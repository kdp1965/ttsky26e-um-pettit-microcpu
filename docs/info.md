## How it works

MicroCPU is a 4-bit accumulator CPU that fits in a sky130 'micro' tile. A micro tile has only
a clock, a reset, eight inputs and eight outputs, so the program is kept outside the chip and
the eight outputs are shared between the program counter and an output port:

- While `clk` is low, `uo_out` is the 8-bit program counter (PC). The ROM, or the
  microcontroller playing the ROM, puts the instruction at that address on `ui_in`.
- On the rising edge of `clk` the instruction is executed.
- While `clk` is high, `uo_out` is the 8-bit output port: register R1 in the upper four bits
  and R0 in the lower four.

The CPU has a 4-bit accumulator A, four 4-bit registers R0 to R3, a carry flag C and a zero
flag Z: 30 flip-flops with the PC. Reset clears the PC only, so a program sets the registers
it uses.

An instruction is a 4-bit opcode in `ui_in[7:4]` and a 4-bit operand `n` in `ui_in[3:0]`. For
the register instructions the operand is a 2-bit function and a 2-bit register number `rr`.

| Opcode | n      | Instruction | Operation                    | Flags |
|--------|--------|-------------|------------------------------|-------|
| 0      | n      | LDI n       | A = n                        | Z     |
| 1      | n      | ADI n       | A = A + n                    | Z C   |
| 2      | n      | ANI n       | A = A & n                    | Z     |
| 3      | n      | ORI n       | A = A \| n                   | Z     |
| 4      | n      | XRI n       | A = A ^ n                    | Z     |
| 5      | n      | CPI n       | compare A with n             | Z C   |
| 6      | 00rr   | ADD r       | A = A + r                    | Z C   |
| 6      | 01rr   | ADC r       | A = A + r + C                | Z C   |
| 6      | 10rr   | SUB r       | A = A - r                    | Z C   |
| 6      | 11rr   | SBC r       | A = A - r - (not C)          | Z C   |
| 7      | 00rr   | AND r       | A = A & r                    | Z     |
| 7      | 01rr   | OR r        | A = A \| r                   | Z     |
| 7      | 10rr   | XOR r       | A = A ^ r                    | Z     |
| 7      | 11rr   | CMP r       | compare A with r             | Z C   |
| 8      | 00rr   | LD r        | A = r                        | Z     |
| 8      | 01rr   | ST r        | r = A                        |       |
| 8      | 10rr   | INC r       | r = r + 1                    | Z     |
| 8      | 11rr   | DEC r       | r = r - 1                    | Z     |
| 9      | xx00   | SHR         | A = A >> 1                   | Z C   |
| 9      | xx01   | RRC         | A = A >> 1, C into bit 3     | Z C   |
| 9      | xx10   | SHL         | A = A << 1                   | Z C   |
| 9      | xx11   | RLC         | A = A << 1, C into bit 0     | Z C   |
| A      | n      | BR n        | PC[3:0] = n                  |       |
| B      | n      | BZ n        | the same if Z is set         |       |
| C      | n      | BNZ n       | the same if Z is clear       |       |
| D      | n      | BC n        | the same if C is set         |       |
| E      | n      | BNC n       | the same if C is clear       |       |
| F      | n      | JMP n       | PC = n * 16                  |       |

C is the carry out of an addition and the bit shifted out by a shift. After a subtraction or
a compare it is set when there was no borrow, so `CPI n` then `BC` branches when A >= n.

The program space is 16 pages of 16 instructions. A branch goes to instruction `n` of the
page it is in, and `JMP n` goes to the start of page `n`. Every other instruction, and a
branch that is not taken, goes on to PC + 1, from the end of one page into the next. A branch
to itself is a halt.

`tools/microcpu.py` in the repository is an assembler and a reference model of the CPU.

## How to test

Reset the chip with `clk` low, then for each instruction:

1. Read the PC from `uo_out`.
2. Put the instruction at that address on `ui_in`.
3. Raise `clk`. The output port can now be read from `uo_out`.
4. Lower `clk`.

`test/fib.asm` is an example: it computes the 8-bit Fibonacci numbers on the output port and
halts with 233. The cocotb bench in `test/` runs it, and 20000 random instructions, against
the reference model.

## External hardware

Something to hold the program: the RP2040 on the Tiny Tapeout demo board, or a parallel ROM
with its address on `uo_out` and its data on `ui_in`. The ROM needs no address latch, because
the instruction only has to be valid at the rising edge of `clk`. To hold the output port
while `clk` is low, add a transparent latch on `uo_out` that is open while `clk` is high (a
74HC573 with `clk` on its latch enable).
