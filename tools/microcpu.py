#!/usr/bin/env python3
# SPDX-FileCopyrightText: © 2026 Ken Pettit
# SPDX-License-Identifier: Apache-2.0
"""MicroCPU assembler and reference model.

    microcpu.py prog.asm            assemble and list
    microcpu.py prog.asm -r 200     ... and run 200 instructions, printing the output port when it changes

Source: one instruction a line, `label:`, `; comment`.  Operands are numbers
(0x.., 0b.., decimal), R0..R3, or a label.  A branch must be to a label in its
own 16-instruction page, and JMP to a label at the start of a page: `.page`
pads with HALT to the next one.  HALT is a branch to itself.
"""
import re
import sys

IMM = {"LDI": 0, "ADI": 1, "ANI": 2, "ORI": 3, "XRI": 4, "CPI": 5}
REG = {"ADD": (6, 0), "ADC": (6, 1), "SUB": (6, 2), "SBC": (6, 3), "AND": (7, 0), "OR": (7, 1), "XOR": (7, 2), "CMP": (7, 3),
       "LD": (8, 0), "ST": (8, 1), "INC": (8, 2), "DEC": (8, 3)}
SHF = {"SHR": 0, "RRC": 1, "SHL": 2, "RLC": 3}
BRA = {"BR": 10, "BZ": 11, "BNZ": 12, "BC": 13, "BNC": 14}


def assemble(text):
    """-> list of bytes (the ROM, from address 0)."""
    lines = []; labels = {}
    for raw in text.splitlines():
        s = raw.split(";")[0].strip()
        while True:
            m = re.match(r"(\w+):\s*(.*)", s)
            if not m: break
            labels[m.group(1)] = len(lines); s = m.group(2)
        if s in (".page", ".align"):
            while len(lines) % 16: lines.append("HALT")
            continue
        if s: lines.append(s)

    def val(t, pc):
        m = re.fullmatch(r"(lo|hi)\((\w+)\)", t)
        if m: v = labels[m.group(2)]; return (v & 15) if m.group(1) == "lo" else (v >> 4)
        if t in labels: return labels[t]
        return int(t, 0)

    rom = []
    for pc, s in enumerate(lines):
        p = s.replace(",", " ").split(); mn = p[0].upper(); arg = p[1] if len(p) > 1 else "0"
        if mn in IMM: op, n = IMM[mn], val(arg, pc)
        elif mn in REG: op, n = REG[mn][0], REG[mn][1] * 4 + int(arg.upper().lstrip("R"))
        elif mn in SHF: op, n = 9, SHF[mn]
        elif mn in BRA:
            op = BRA[mn]; t = labels[arg] if arg in labels else (pc & 0xF0) | int(arg, 0)
            if t >> 4 != pc >> 4: raise ValueError("0x%02x: branch to 0x%02x, in another page: %s" % (pc, t, s))
            n = t & 15
        elif mn == "JMP":
            op = 15; n = (labels[arg] >> 4) if arg in labels else int(arg, 0)
            if arg in labels and labels[arg] & 15: raise ValueError("line %d: JMP to %s at 0x%02x, not a multiple of 16" % (pc, arg, labels[arg]))
        elif mn == "HALT": op, n = 10, pc & 15
        elif mn == "NOP": op, n = 3, 0          # ORI 0 (it does set Z from A)
        else: raise ValueError("line %d: %s" % (pc, s))
        rom.append((op << 4) | (n & 15))
    return rom


class Model:
    def __init__(self): self.pc = 0; self.a = 0; self.r = [0, 0, 0, 0]; self.c = 0; self.z = 0

    def reset(self): self.pc = 0          # the chip's reset: the PC only

    @property
    def port(self): return (self.r[1] << 4) | self.r[0]

    def step(self, ins):
        op, n = ins >> 4, ins & 15; k = n & 3; f = n >> 2; a = self.a; rv = self.r[k]; c = self.c
        res = None; cn = None; pc = (self.pc + 1) & 255
        add = lambda x, y, ci: ((x + y + ci) & 15, (x + y + ci) >> 4)
        if op == 0: res = n
        elif op == 1: res, cn = add(a, n, 0)
        elif op == 2: res = a & n
        elif op == 3: res = a | n
        elif op == 4: res = a ^ n
        elif op == 5: res, cn = add(a, n ^ 15, 1)
        elif op == 6: res, cn = add(a, rv if f < 2 else rv ^ 15, (0, c, 1, c)[f])
        elif op == 7:
            if f == 3: res, cn = add(a, rv ^ 15, 1)
            else: res = (a & rv, a | rv, a ^ rv)[f]
        elif op == 8:
            if f == 0: res = rv
            elif f == 1: self.r[k] = a
            else: res = (rv + (1 if f == 2 else 15)) & 15; self.r[k] = res
        elif op == 9:
            if n & 2: res, cn = add(a, a, c if n & 1 else 0)
            else: res = (a >> 1) | ((c << 3) if n & 1 else 0); cn = a & 1
        elif op == 15: pc = n << 4
        else:
            if (True, self.z, not self.z, self.c, not self.c)[op - 10]: pc = (self.pc & 0xF0) | n
        if res is not None:
            self.z = int(res == 0)
            if op < 8 and not (op == 5 or (op == 7 and f == 3)) or op == 9 or (op == 8 and f == 0): self.a = res
        if cn is not None: self.c = cn
        self.pc = pc


if __name__ == "__main__":
    rom = assemble(open(sys.argv[1]).read())
    for i, b in enumerate(rom): print("%02x: %02x" % (i, b))
    if "-r" in sys.argv:
        m = Model(); last = None
        for i in range(int(sys.argv[sys.argv.index("-r") + 1])):
            m.step(rom[m.pc] if m.pc < len(rom) else 0xA0 | (m.pc & 15))
            if m.port != last: last = m.port; print("step %4d  pc %02x  port %02x (%d)" % (i, m.pc, last, last))
