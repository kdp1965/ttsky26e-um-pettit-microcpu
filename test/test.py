# SPDX-FileCopyrightText: © 2026 Ken Pettit
# SPDX-License-Identifier: Apache-2.0
"""The bench plays the ROM: with clk low it reads the program counter from
uo_out and puts the instruction at that address on ui_in; with clk high it
reads the output port.  Both are checked against the model in
tools/microcpu.py after every instruction.

  - random instructions (STEPS from the environment, default 20000), with a
    reset now and then;
  - the Fibonacci program test/fib.asm, to its HALT with 233 on the port.
"""
import os
import random
import sys

import cocotb
from cocotb.triggers import Timer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
from microcpu import Model, assemble  # noqa: E402

HALF = 10  # ns


async def reset(dut):
    dut.clk.value = 0
    dut.ui_in.value = 0
    dut.rst_n.value = 0
    await Timer(HALF, unit="ns")
    dut.rst_n.value = 1
    await Timer(HALF, unit="ns")


INIT = assemble("LDI 0\n ST R0\n ST R1\n ST R2\n ST R3\n ADI 0")   # every register, C and Z


async def start(dut):
    """Reset, then the instructions that give every flop a value (reset clears the PC only)."""
    await reset(dut)
    for ins in INIT:
        dut.ui_in.value = ins
        await Timer(HALF, unit="ns")
        dut.clk.value = 1
        await Timer(HALF, unit="ns")
        dut.clk.value = 0
    await Timer(1, unit="ns")
    m = Model()
    for ins in INIT:
        m.step(ins)
    return m


async def step(dut, m, rom, what, port=True):
    """One instruction; clk is low on entry and on exit.  port=False: do not compare the port."""
    pc = int(dut.uo_out.value)
    assert pc == m.pc, "%s: PC %02x, model %02x" % (what, pc, m.pc)
    ins = rom(pc)
    dut.ui_in.value = ins
    await Timer(HALF, unit="ns")
    dut.clk.value = 1
    m.step(ins)
    await Timer(HALF, unit="ns")
    got = int(dut.uo_out.value) if port else m.port
    assert got == m.port, "%s after %02x at %02x: port %02x, model %02x" % (what, ins, pc, got, m.port)
    dut.clk.value = 0
    await Timer(1, unit="ns")
    return ins


@cocotb.test()
async def test_random(dut):
    rng = random.Random(1)
    steps = int(os.environ.get("STEPS", "20000"))
    m = await start(dut)
    seen = set()
    for i in range(steps):
        r = rng.random()
        # mostly ALU instructions, so that the state gets around; every instruction and operand occurs
        ins = rng.randrange(256) if r < 0.5 else rng.randrange(0xA0)
        got = await step(dut, m, lambda pc: ins, "step %d" % i)
        seen.add(got)
        if rng.random() < 0.002:
            await reset(dut)
            m.reset()
    assert len(seen) == 256, "only %d of 256 instructions were tried" % len(seen)
    dut._log.info("%d random instructions, all 256 encodings, PC and port equal to the model", steps)


@cocotb.test()
async def test_fibonacci(dut):
    with open(os.path.join(HERE, "fib.asm")) as f:
        rom = assemble(f.read())
    await reset(dut)
    m = Model()
    m.r = [9, 9, 9, 9]          # the program must not depend on what the registers held
    ports = []
    for i in range(2000):
        pc_before = m.pc
        ins = await step(dut, m, lambda pc: rom[pc], "fib step %d" % i, port=i >= 3)   # by then it has set R0 and R1
        p = int(m.port)
        if ins >> 4 == 0xA and ins & 15 == pc_before & 15:
            break
        if not ports or ports[-1] != p:
            ports.append(p)
    else:
        assert False, "no HALT"
    assert m.port == 233, "halted with %d on the port" % m.port
    dut._log.info("halted after %d instructions with %d on the port", i + 1, m.port)
