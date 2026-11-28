#!/usr/bin/env python3
# SPDX-FileCopyrightText: © 2026 Ken Pettit
# SPDX-License-Identifier: Apache-2.0
"""MicroCPU assembler and reference model.

    microcpu.py prog.asm            assemble and list
    microcpu.py prog.asm -r 200     ... and run 200 words, printing R1:R0 and the output ports when they change

Source: one instruction a line, `label:`, `; comment`, `NAME = number` for a
constant.  Operands are numbers (0x.., 0b.., decimal), R0..R3, a label or a constant.

  - BR BZ BNZ BC label: the label must be in the same 16-word page.
    `.page` pads with HALT to the next page.  HALT is a branch to itself.
  - JMP JZ JNZ JC JNC label: two words, the second the 12-bit address.
  - CALL label, RET, JPX: jumps too (two words).  The host keeps the return
    addresses; JPX goes to the address {A, R1, R0}.
  - IN p (p = 0..14): A = input port p.  OUT p (p = 0..9): output port p = A.
  - LDM: A = mem[{R1, R0}].  STM: mem[{R1, R0}] = A.  STN: mem[{R3, R2}] = A.
    The memory and the ports
    are the host's (class Host); the chip only ever sees A = ui_in[3:0], and
    does nothing for OUT, STM and STN.

The ROM is a list of 12-bit words: an instruction is the low 8 bits, the word
after a jump is an address.
"""
import re
import sys

IMM = {"LDI": 0, "ADI": 1, "ANI": 2, "ORI": 3, "XRI": 4, "CPI": 5, "IN": 14}
REG = {"ADD": (6, 0), "ADC": (6, 1), "SUB": (6, 2), "SBC": (6, 3), "AND": (7, 0), "OR": (7, 1), "XOR": (7, 2), "CMP": (7, 3),
       "LD": (8, 0), "ST": (8, 1), "INC": (8, 2), "DEC": (8, 3)}
SHF = {"SHR": 0, "RRC": 1, "SHL": 2, "RLC": 3}
BRA = {"BR": 10, "BZ": 11, "BNZ": 12, "BC": 13}
JMP = {"JMP": 0, "JZ": 1, "JNZ": 2, "JC": 3, "JNC": 4, "CALL": 5, "RET": 6, "JPX": 7}


def assemble(text):
    """-> list of 12-bit words (the ROM, from address 0)."""
    lines = []; labels = {}; pc = 0           # lines: (address, source)
    for raw in text.splitlines():
        s = raw.split(";")[0].strip()
        while True:
            m = re.match(r"(\w+):\s*(.*)", s)
            if not m: break
            labels[m.group(1)] = pc; s = m.group(2)
        m = re.fullmatch(r"(\w+)\s*=\s*(\S+)", s)
        if m: labels[m.group(1)] = int(m.group(2), 0); continue       # NAME = number: a constant
        if s == ".page":
            while pc % 16: lines.append((pc, "HALT")); pc += 1
            continue
        if s: lines.append((pc, s)); pc += 2 if s.split()[0].upper() in JMP else 1

    rom = []
    for pc, s in lines:
        p = s.replace(",", " ").split(); mn = p[0].upper(); arg = p[1] if len(p) > 1 else "0"
        def num(t):
            m = re.fullmatch(r"(lo|mid|hi)\((\w+)\)", t)
            if m: return (labels[m.group(2)] >> {"lo": 0, "mid": 4, "hi": 8}[m.group(1)]) & 15
            return labels[t] if t in labels else int(t, 0)
        if mn == "IN" and not 0 <= num(arg) <= 14: raise ValueError("0x%03x: IN port 0..14: %s" % (pc, s))
        if mn in IMM: rom.append((IMM[mn] << 4) | (num(arg) & 15))
        elif mn in REG: rom.append((REG[mn][0] << 4) | (REG[mn][1] * 4 + int(arg.upper().lstrip("R"))))
        elif mn in SHF: rom.append(0x90 | SHF[mn])
        elif mn == "OUT":
            if not 0 <= num(arg) <= 9: raise ValueError("0x%03x: OUT port 0..9: %s" % (pc, s))
            rom.append(0x94 + num(arg))
        elif mn == "STM": rom.append(0x9F)
        elif mn == "STN": rom.append(0x9E)
        elif mn == "LDM": rom.append(0xEF)
        elif mn in BRA:
            t = labels[arg] if arg in labels else (pc & 0xFF0) | int(arg, 0)
            if t >> 4 != pc >> 4: raise ValueError("0x%03x: branch to 0x%03x, in another page: %s" % (pc, t, s))
            rom.append((BRA[mn] << 4) | (t & 15))
        elif mn in JMP: rom += [0xF0 | JMP[mn], num(arg) & 0xFFF]
        elif mn == "HALT": rom.append(0xA0 | (pc & 15))
        elif mn == "NOP": rom.append(0x30)       # ORI 0 (it does set Z from A)
        else: raise ValueError("0x%03x: %s" % (pc, s))
    return rom


class Model:
    """One step() per word (four clocks).  For an instruction the argument is ui_in; for a JMP's address word, the address."""

    def __init__(self): self.pc = 0; self.a = 0; self.r = [0, 0, 0, 0]; self.c = 0; self.z = 0; self.pend = 0; self.jt = 0

    def reset(self): self.pc = 0; self.pend = 0          # the chip's reset: not the registers or flags

    @property
    def port(self): return (self.r[1] << 4) | self.r[0]

    @property
    def port2(self): return (self.r[3] << 4) | self.r[2]

    def step(self, w):
        nxt = (self.pc + 1) & 0xFFF
        if self.pend:
            self.pc = (w & 0xFFF) if self.jt else nxt; self.pend = 0; return
        op, n = (w >> 4) & 15, w & 15; k = n & 3; f = n >> 2; a = self.a; rv = self.r[k]; c = self.c
        res = None; cn = None
        add = lambda x, y, ci: ((x + y + ci) & 15, (x + y + ci) >> 4)
        if op in (0, 14): res = n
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
            if n >= 4: pass                      # OUT, STN, STM: the host's
            elif n & 2: res, cn = add(a, a, c if n & 1 else 0)
            else: res = (a >> 1) | ((c << 3) if n & 1 else 0); cn = a & 1
        else:
            cond = lambda i: bool((1, self.z, not self.z, self.c, not self.c, 1, 1, 1)[i])
            if op == 15: self.jt = int(cond(n & 7)); self.pend = 1
            elif cond(op - 10): nxt = (self.pc & 0xFF0) | n
        if res is not None:
            self.z = int(res == 0)
            if not (op == 5 or (op == 7 and f == 3) or (op == 8 and f >= 2)): self.a = res
        if cn is not None: self.c = cn
        self.pc = nxt


class Host:
    """What sits on the other side of the pins: the ROM, 256 nibbles of memory, input and output ports, the return addresses."""

    def __init__(self, rom, inputs=None):
        self.rom = rom; self.mem = [0] * 256; self.out = [0] * 10; self.inputs = inputs or (lambda p: 0)
        self.stack = []; self.last = 0

    def present(self, pc, pend, a, port):
        """What to put on ui_in for the word at pc (for a jump's address, the 12-bit address).  a, port: A and {R1, R0} as read from the pins."""
        w = self.rom[pc] if pc < len(self.rom) else 0xA0 | (pc & 15)
        if pend:
            if self.last == 0xF6: return self.stack.pop() if self.stack else 0     # RET
            if self.last == 0xF7: return (a << 8) | port                           # JPX
            return w
        w &= 0xFF
        if w >> 4 == 0xE: w = 0xE0 | ((self.mem[port] if w & 15 == 15 else self.inputs(w & 15)) & 15)
        if w == 0xF5: self.stack.append((pc + 2) & 0xFFF)                          # CALL
        self.last = w
        return w

    def took(self, ui, pend, a, port, port2):
        """After the word: what the host does with the A, {R1, R0} and {R3, R2} it read from the pins."""
        if not pend and ui >> 4 == 9 and ui & 15 >= 4:
            if ui & 15 == 15: self.mem[port] = a
            elif ui & 15 == 14: self.mem[port2] = a
            else: self.out[(ui & 15) - 4] = a


def run(rom, limit=10000000, inputs=None):
    """The model with its host, from reset until a branch to itself.  -> (words, model, host)"""
    m = Model(); h = Host(rom, inputs)
    for count in range(1, limit + 1):
        pc, pend = m.pc, m.pend
        ui = h.present(pc, pend, m.a, m.port); m.step(ui); h.took(ui, pend, m.a, m.port, m.port2)
        if not pend and m.pc == pc: break
    return count, m, h


if __name__ == "__main__":
    rom = assemble(open(sys.argv[1]).read())
    for i, b in enumerate(rom): print("%03x: %03x" % (i, b))
    if "-r" in sys.argv:
        m = Model(); h = Host(rom); last = None
        for i in range(int(sys.argv[sys.argv.index("-r") + 1])):
            pend = m.pend; ui = h.present(m.pc, pend, m.a, m.port); m.step(ui); h.took(ui, pend, m.a, m.port, m.port2)
            now = (m.port, tuple(h.out))
            if now != last: last = now; print("word %4d  pc %03x  R1:R0 %02x (%d)  out %s" % (i, m.pc, m.port, m.port, " ".join("%x" % v for v in h.out)))
        used = max([i for i, v in enumerate(h.mem) if v] + [0])
        print("mem:", " ".join("%x" % v for v in h.mem[:used + 1]))
