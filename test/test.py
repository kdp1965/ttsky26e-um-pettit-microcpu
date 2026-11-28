# SPDX-FileCopyrightText: © 2026 Ken Pettit
# SPDX-License-Identifier: Apache-2.0
"""The bench is the host.  For every word (four clocks) it presents the
instruction, or a JMP's address three bits a clock, and reads from uo_out what
the chip shows a host: the flags, then PC[11:8] and A, on the last clock, then
{R1, R0}, then PC[7:0].  All are checked against tools/microcpu.py.

  - random words (STEPS from the environment, default 30000), with a reset
    now and then;
  - the Fibonacci program test/fib.asm, to its HALT with 233 on {R1, R0};
  - test/mem.asm, which fills and sums the host's memory: the bench keeps
    that memory and the ports from what it reads on the pins (class Host).
"""
import os
import random
import sys

import cocotb
from cocotb.triggers import Timer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
from microcpu import Host, Model, assemble  # noqa: E402

HALF = 10  # ns


async def reset(dut):
    dut.clk.value = 0
    dut.ui_in.value = 0
    dut.rst_n.value = 0
    await Timer(HALF, unit="ns")
    dut.rst_n.value = 1
    await Timer(HALF, unit="ns")


async def word(dut, m, w, what, check=True):
    """Four clocks.  w: ui_in for an instruction, the 12-bit address after a JMP.  clk is low on entry and on exit.
    check=False: the registers are not known yet, so only the PC is compared.  Returns the A and {R1, R0} read."""
    lo = int(dut.uo_out.value)
    assert lo == m.pc & 0xFF, "%s: PC[7:0] %02x, model PC %03x" % (what, lo, m.pc)
    operand = m.pend
    m.step(w)
    for ph in range(4):
        dut.ui_in.value = ((w >> (3 * ph)) & 7) if operand else w
        await Timer(HALF, unit="ns")
        if ph == 3:
            v = int(dut.uo_out.value) if check else int(str(dut.uo_out.value)[-4:], 2) | (m.a << 4)
            assert v == (m.a << 4) | (m.pc >> 8), \
                "%s after %03x: A %x PC[11:8] %x, model %x %x" % (what, w, v >> 4, v & 15, m.a, m.pc >> 8)
        dut.clk.value = 1
        await Timer(HALF, unit="ns")
        if ph == 2 and check:   # phase 3, clk high: the flags
            f = int(dut.uo_out.value) >> 4 & 3
            assert f == (m.z << 1) | m.c, "%s after %03x: Z C = %d %d, model %d %d" % (what, w, f >> 1, f & 1, m.z, m.c)
        if ph == 3:
            port = int(dut.uo_out.value) if check else m.port
            assert port == m.port, "%s after %03x: {R1, R0} %02x, model %02x" % (what, w, port, m.port)
        dut.clk.value = 0
    await Timer(1, unit="ns")
    return v >> 4, port


INIT = assemble("LDI 0\n ST R0\n ST R1\n ST R2\n ST R3\n ADI 0")   # every register, C and Z


async def start(dut):
    """Reset, then the instructions that give every flop a value (reset clears the PC, the phase and the JMP state only)."""
    await reset(dut)
    m = Model()
    for i, w in enumerate(INIT):
        await word(dut, m, w, "init %d" % i, check=False)
    return m


@cocotb.test()
async def test_random(dut):
    rng = random.Random(1)
    steps = int(os.environ.get("STEPS", "30000"))
    m = await start(dut)
    seen = set(); jumps = [0, 0]
    for i in range(steps):
        if m.pend:
            w = rng.randrange(4096); jumps[m.jt] += 1
        else:
            r = rng.random()
            # mostly ALU instructions, so that the state gets around; every instruction and operand occurs
            w = rng.randrange(256) if r < 0.5 else rng.randrange(0xA0)
            seen.add(w)
        await word(dut, m, w, "word %d" % i)
        if rng.random() < 0.002:
            await reset(dut)
            m.reset()
    assert len(seen) == 256, "only %d of 256 instructions were tried" % len(seen)
    dut._log.info("%d random words, all 256 instructions, %d jumps taken and %d not: PC, flags, A and {R1, R0} equal to the model", steps, jumps[1], jumps[0])


@cocotb.test()
async def test_fibonacci(dut):
    with open(os.path.join(HERE, "fib.asm")) as f:
        rom = assemble(f.read())
    await reset(dut)
    m = Model()
    for i in range(3000):
        pc = m.pc
        await word(dut, m, rom[pc], "fib word %d" % i, check=i >= 10)   # by then it has set the registers and both flags
        if m.pc == pc:
            break
    else:
        assert False, "no HALT"
    assert m.port == 233, "halted with %d in {R1, R0}" % m.port
    dut._log.info("halted after %d words with %d in {R1, R0}", i + 1, m.port)


@cocotb.test()
async def test_memory(dut):
    """mem.asm: STM, LDM and OUT.  The host's memory and ports are filled from the pins, not from the model."""
    with open(os.path.join(HERE, "mem.asm")) as f:
        host = Host(assemble(f.read()))
    await reset(dut)
    m = Model()
    for i in range(3000):
        pc, pend = m.pc, m.pend
        ui = host.present(pc, pend, m.port)
        a, port = await word(dut, m, ui, "mem word %d" % i, check=i >= 8)   # by then it has set A, R0, R1 and both flags (ADI)
        host.took(ui, pend, a, port)
        if m.pc == pc:
            break
    else:
        assert False, "no HALT"
    want = [(3 + 5 * k) & 15 for k in range(32)]
    assert host.mem[:32] == want, "memory %s" % host.mem[:32]
    total = host.out[0] | (host.out[1] << 4)
    assert total == sum(want) & 255, "sum on the output ports %d, expected %d" % (total, sum(want) & 255)
    dut._log.info("halted after %d words: 32 nibbles stored and read back, sum %d on output ports 0 and 1", i + 1, total)
