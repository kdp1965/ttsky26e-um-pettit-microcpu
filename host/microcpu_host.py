# SPDX-License-Identifier: Apache-2.0
"""microcpu_host.py - the host side of tt_um_pettit_microcpu in MicroPython, for
the RP2 on a Tiny Tapeout demo board (written on the FPGA breakout, TTDBv3,
RP2350B: clk GPIO 16, ui_in GPIO 17..24, uo_out GPIO 33..40).

One PIO state machine does a whole word of the protocol: it takes 32 bits (what
to put on ui_in for each of the four clocks, low byte first), gives the four
clocks, and returns the five things the chip shows a host, as two words:

    first   bits  7:0   phase 1, clk high   R3 in [7:4], R2 in [3:0] (as before the instruction)
            bits 15:8   phase 3, clk high   [5] = Z, [4] = C
            bits 23:16  phase 3, clk low    A in [7:4], the next PC[11:8] in [3:0]
            bits 31:24  phase 0, clk high   R1 in [7:4], R0 in [3:0]
    second  bits 31:24  phase 0, clk low    the next PC[7:0]

    from ttboard.boot.demoboard_detect import DemoboardDetect
    from ttboard.demoboard import DemoBoard
    from ttboard.mode import RPMode
    DemoboardDetect.probe(); tt = DemoBoard()
    tt.shuttle.tt_um_pettit_microcpu.enable()
    tt.clock_project_stop(); tt.mode = RPMode.ASIC_RP_CONTROL
    import microcpu_host
    cpu = microcpu_host.Cpu(tt)                 # a 500 kHz clock; Cpu(tt, freq, half, late) for others
    print(cpu.run("/fib.rom"))                  # about 150,000 words a second
    cpu.close()

Cpu asks the RP2 for every word.  FastCpu does not: the PIO turns the program
counter it reads into the address of a table entry and DMA channels fetch that
entry into the PIO; LDM and STM are served the same way from a table that is
the memory; only IN, OUT, CALL, RET and JPX reach Python, through an interrupt.  (It has
no STN: nothing in it reads {R3, R2}.)

    fast = microcpu_host.FastCpu(tt)            # an 11 MHz clock on a 133 MHz RP2350
    fast.load("/fib.rom")
    print(fast.run())
"""
import gc
import time
from array import array

import micropython
import rp2
import uctypes
from machine import Pin, mem32

CLK_PIN = 16
UI_PIN = 17
UO_PIN = 33


def _program(half, late):
    """The PIO program for a half-clock of `half` PIO cycles (2..16).

    Each of the first three bytes is on the pins for only half a clock, and the way from this
    chip to the project and back takes time (pads, the Tiny Tapeout mux or the FPGA, and the
    PIO's input synchronizer).  late = 0 reads a byte in the last cycle of its half-clock,
    which is right when a half-clock is much longer than that round trip.  late = 1..half-1
    reads it that many cycles after the half-clock has ended: the pins still show it then,
    for as long as the round trip takes, so the clock can be faster than the round trip.
    The last byte, PC[7:0], stays until the next word and is read when it has settled."""
    H = half
    S = late

    @rp2.asm_pio(out_init=(rp2.PIO.OUT_LOW,) * 8, sideset_init=rp2.PIO.OUT_LOW,
                 out_shiftdir=rp2.PIO.SHIFT_RIGHT, in_shiftdir=rp2.PIO.SHIFT_RIGHT,
                 autopull=True, pull_thresh=32, autopush=True, push_thresh=32)
    def early():
        wrap_target()
        out(pins, 8).side(0)[H - 1]     # phase 0: the instruction.  It waits here, clk low, for the next word
        nop().side(1)[H - 2]            # the first edge: phase 1
        in_(pins, 8).side(1)            # R3, R2
        out(pins, 8).side(0)[H - 1]     # phase 1
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 2
        nop().side(1)[H - 2]            # the third edge: phase 3
        in_(pins, 8).side(1)            # the flags
        out(pins, 8).side(0)[H - 2]     # phase 3
        in_(pins, 8).side(0)            # A and PC[11:8]
        nop().side(1)[H - 2]            # the fourth edge: the instruction is done
        in_(pins, 8).side(1)            # R1, R0: the first word goes
        nop().side(0)[H - 2]
        in_(pins, 8).side(0)            # PC[7:0]
        push().side(0)
        wrap()

    @rp2.asm_pio(out_init=(rp2.PIO.OUT_LOW,) * 8, sideset_init=rp2.PIO.OUT_LOW,
                 out_shiftdir=rp2.PIO.SHIFT_RIGHT, in_shiftdir=rp2.PIO.SHIFT_RIGHT,
                 autopull=True, pull_thresh=32, autopush=True, push_thresh=32)
    def delayed():
        wrap_target()
        out(pins, 8).side(0)[H - 1]     # phase 0
        nop().side(1)[H - 1]            # the first edge: phase 1, clk high: R3, R2 are on their way
        out(pins, 8).side(0)[S - 1]     # phase 1, clk low
        in_(pins, 8).side(0)[H - S - 1] # ... R3, R2 arrive
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 2
        nop().side(1)[H - 1]            # the third edge: phase 3, clk high: the flags are on their way
        out(pins, 8).side(0)[S - 1]     # phase 3, clk low
        in_(pins, 8).side(0)[H - S - 1] # ... the flags arrive
        nop().side(1)[S - 1]            # the fourth edge
        in_(pins, 8).side(1)[H - S - 1] # ... A and PC[11:8]
        nop().side(0)[S - 1]
        in_(pins, 8).side(0)[H - S - 1] # ... R1, R0: the first word goes
        nop().side(0)[H - 1]            # PC[7:0] has all the time it needs
        in_(pins, 8).side(0)
        push().side(0)
        wrap()

    return delayed if late else early


class Cpu:
    def __init__(self, tt, freq=2_000_000, half=2, late=0, sm_id=4):
        """freq: of the PIO.  The project's clock is freq / (2 * half) while a word is given."""
        assert 2 <= half <= 16 and 0 <= late < half
        self.tt = tt
        assert sm_id == 4                           # PIO1, state machine 0: _loop has its registers
        rp2.PIO(1).gpio_base(Pin(16))               # uo_out is above GPIO 31
        self.prog = _program(half, late)
        self.sm = rp2.StateMachine(sm_id, self.prog, freq=freq, out_base=Pin(UI_PIN), in_base=Pin(UO_PIN), sideset_base=Pin(CLK_PIN))
        self.mem = bytearray(256)
        self.out = bytearray(10)
        self.inp = bytearray(15)                    # the input ports
        self.stack = array("H", [0] * 64)           # CALL's return addresses
        self.reset()

    def reset(self):
        self.sm.active(0)
        self.tt.reset_project(True)
        self.sm.restart()
        while self.sm.rx_fifo():
            self.sm.get()
        self.sm.active(1)                           # it stops at the first out, clk low
        self.tt.reset_project(False)
        self.pc = 0; self.pend = False; self.r = 0; self.a = 0; self.flags = 0

    def word(self, u):
        """Four clocks with the 32 bits u on ui_in, a byte a clock; returns the two words read."""
        self.sm.put(u)
        return self.sm.get(), self.sm.get()

    def stream(self, stim, expect):
        """Files of 4-byte words to send, and of 16 bytes a word to compare with what comes back: value and
        mask for the first word read, value and mask for the second.  Returns (words, mismatches, the first few)."""
        bad = 0; first = []; n = 0
        with open(stim, "rb") as fs, open(expect, "rb") as fe:
            while True:
                s = fs.read(4)
                if len(s) < 4:
                    break
                e = fe.read(16)
                x, y = self.word(int.from_bytes(s, "little"))
                v = int.from_bytes(e[:4], "little"); m = int.from_bytes(e[4:8], "little")
                if ((x ^ v) & m) or ((y ^ int.from_bytes(e[8:12], "little")) & int.from_bytes(e[12:], "little")):
                    bad += 1
                    if len(first) < 5:
                        first.append((n, "%08x %02x" % (x, y >> 24), "%08x" % v, "%08x" % m))
                n += 1
        return n, bad, first

    def run(self, rom_path, limit=10000000):
        """Run the program (a file of 2-byte words) from reset until it halts on a branch to itself.
        The memory and the ports are here, in the host.  Returns the number of words given."""
        with open(rom_path, "rb") as f:
            rom = f.read()
        self.reset()
        st = array("I", [0, 0, 0, 0, 0])
        _loop(rom, len(rom) // 2, self.mem, self.out, self.inp, self.stack, limit, st)
        self.pc, self.r, self.a, self.flags = st[0], st[1], st[2], st[3]
        return st[4]

    def close(self):
        self.sm.active(0)
        rp2.PIO(1).remove_program(self.prog)


@micropython.viper
def _loop(rom, n: int, mem, out, inp, stack, limit: int, st):
    """Cpu.run's loop, compiled: PIO1's state machine 0 through its registers."""
    txf = ptr32(0x50300010); rxf = ptr32(0x50300020); fstat = ptr32(0x50300004)
    r16 = ptr16(rom); m = ptr8(mem); o = ptr8(out); ip = ptr8(inp); s = ptr32(st); sk = ptr16(stack)
    pc = 0; pend = 0; r = 0; ui = 0; a = 0; x = 0; x2 = 0; count = 0; u = 0; w = 0; sp = 0
    while count < limit:
        count += 1
        if pc < n:
            w = r16[pc]
        else:
            w = 0xA0 | (pc & 15)
        if pend:
            if ui == 0xF6:                          # RET
                sp = (sp - 1) & 63; w = sk[sp]
            elif ui == 0xF7:                        # JPX
                w = (a << 8) | r
            u = (w & 7) | (((w >> 3) & 7) << 8) | (((w >> 6) & 7) << 16) | (((w >> 9) & 7) << 24)
        else:
            ui = w & 0xFF
            if (ui >> 4) == 0xE:
                if (ui & 15) == 15:
                    ui = 0xE0 | (m[r] & 15)
                else:
                    ui = 0xE0 | (ip[ui & 15] & 15)
            elif ui == 0xF5:                        # CALL
                sk[sp] = (pc + 2) & 0xFFF; sp = (sp + 1) & 63
            u = ui * 0x01010101
        txf[0] = u
        while fstat[0] & 0x100:
            pass
        x = rxf[0]
        while fstat[0] & 0x100:
            pass
        x2 = rxf[0]
        a = (x >> 20) & 15; r = (x >> 24) & 0xFF
        npc = (((x >> 16) & 15) << 8) | ((x2 >> 24) & 0xFF)
        halted = 0
        if pend:
            pend = 0
        else:
            if (ui >> 4) == 9 and (ui & 15) >= 4:
                if (ui & 15) == 15:
                    m[r] = a
                elif (ui & 15) == 14:
                    m[x & 0xFF] = a                 # STN: {R3, R2}
                else:
                    o[(ui & 15) - 4] = a
            if npc == pc:
                halted = 1
            if (ui >> 4) == 0xF:
                pend = 1
        pc = npc
        if halted:
            break
    s[0] = pc; s[1] = r; s[2] = a; s[3] = (x >> 12) & 3; s[4] = count


# ---------------------------------------------------------------------------
# FastCpu: the PIO and the DMA fetch the program and serve the memory without the processor
#
#   PIO1 sm0  fetch   the PC from the pins -> the address of a program table entry -> (DMA a, b) -> its
#                     two words back: what kind of instruction, and its four ui_in bytes
#   PIO2 sm0  read    {R1, R0} after every instruction -> the address of a memory cell -> (DMA c, d) ->
#                     that cell to fetch, which uses it if the next instruction is LDM
#   PIO2 sm1  write   on STM: A and {R1, R0} -> two addresses -> (DMA x, e) -> one word copied from a
#                     table of the sixteen possible cells into the memory
#   PIO2 sm2  watch   A after every instruction -> (DMA f) -> a word of RAM, for IN and OUT, which are
#                     Python's: an interrupt, and fetch waits for the word
#
# A memory cell is the four ui_in bytes that load it: 0xE0 | nibble, four times.

PIO1 = 0x50300000
PIO2 = 0x50400000
DMA = 0x50000000
DREQ_PIO1_TX0 = 8
DREQ_PIO1_RX0 = 12
DREQ_PIO2_RX0 = 20
ENDLESS = 0xF0000001            # RP2350: a transfer count that does not run out
IRQ_NEXT_5 = 0xC01D             # "irq next 5": raise flag 5 of the next PIO block (RP2350)
PLAIN, LDM, STM, TRAP = 0, 1, 2, 3


def _fast_programs(H, S, L, D2, G):
    """H: PIO cycles in half a clock.  S: a byte is read S cycles after its half-clock ended.
    L: cycles from an edge of clk to the instruction after the wait that saw it.
    D2: cycles the memory address waits, so that a store before it has landed.
    G: more cycles before fetch asks for the next entry, so that the memory cell is there first."""
    wake = IRQ_NEXT_5               # inside an asm_pio function only its own names and these are known
    CLK = CLK_PIN                   # MicroPython takes the PIO's GPIO base off a wait's GPIO number

    @rp2.asm_pio(out_init=(rp2.PIO.OUT_LOW,) * 8, sideset_init=rp2.PIO.OUT_LOW,
                 out_shiftdir=rp2.PIO.SHIFT_RIGHT, in_shiftdir=rp2.PIO.SHIFT_LEFT,
                 autopull=True, pull_thresh=32)
    def fetch():
        # y = the program table's address >> 15.  The entry for a PC is at (y << 15) | (PC << 3).
        mov(isr, y).side(0)             # after reset: PC[11:8] = 0
        in_(null, 4).side(0)
        wrap_target()
        in_(pins, 8).side(0)            # PC[7:0]
        in_(null, 3).side(0)
        push().side(0)                  # the address: DMA brings the two words of the entry
        out(isr, 32).side(0)            # (first, already waiting: the memory cell at {R1, R0})
        out(x, 32).side(0)              # the kind of instruction
        jmp(not_x, "go").side(0)        # PLAIN
        jmp(x_dec, "k1").side(0)
        label("k1")
        jmp(not_x, "ldm").side(0)
        jmp(x_dec, "k2").side(0)
        label("k2")
        jmp(not_x, "stm").side(0)
        irq(0).side(0)                  # TRAP: tell Python,
        out(null, 32).side(0)           # drop the table's word; the next out waits for Python's
        jmp("go").side(0)
        label("ldm")
        out(null, 32).side(0)           # LDM: the memory cell in place of the table's word
        mov(osr, isr).side(0)
        jmp("go").side(0)
        label("stm")
        word(wake).side(0)              # STM: wake the writer
        label("go")
        out(pins, 8).side(0)[H - 1]     # phase 0
        mov(isr, y).side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 1
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 2
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 3
        nop().side(1)[S - 1]            # the fourth edge
        in_(pins, 4).side(1)[H - S - 1] # PC[11:8], read late
        nop().side(0)[15]               # clk low: PC[7:0] settles, and the memory cell arrives
        nop().side(0)[G]
        wrap()

    # The three below follow clk: after the third falling
    # edge of a word, phase 3 has begun; A is read H + S cycles later and {R1, R0} 2H + S.

    @rp2.asm_pio(in_shiftdir=rp2.PIO.SHIFT_LEFT)
    def read():
        # y = the memory block's address >> 11.  Cell r is at (y << 11) | (r << 2).
        wrap_target()
        set(x, 2)
        label("e")
        wait(1, gpio, CLK)
        wait(0, gpio, CLK)
        jmp(x_dec, "e")
        mov(isr, y)
        in_(null, 1)[2 * H + S - L - 4]
        in_(pins, 8)                    # R1, R0
        in_(null, 2)[D2]
        push()
        wrap()

    @rp2.asm_pio(in_shiftdir=rp2.PIO.SHIFT_LEFT)
    def write():
        # osr = all ones.  The cell for A is at (y << 11) | 0x400 | (byte << 2), byte = {A, PC[11:8]}.
        wrap_target()
        wait(1, irq, 5)                 # an STM is about to be given
        mov(isr, y)
        in_(osr, 1)
        set(x, 2)
        label("e")
        wait(1, gpio, CLK)
        wait(0, gpio, CLK)
        jmp(x_dec, "e")
        nop()[H + S - L - 3]
        in_(pins, 8)                    # A (and PC[11:8])
        in_(null, 2)
        push()                          # where to copy from
        mov(isr, y)
        in_(null, 1)[H - 5]
        in_(pins, 8)                    # R1, R0
        in_(null, 2)
        push()                          # where to copy to: this starts the copy
        wrap()

    @rp2.asm_pio(in_shiftdir=rp2.PIO.SHIFT_RIGHT, autopush=True, push_thresh=8)
    def watch():
        wrap_target()
        set(x, 2)
        label("e")
        wait(1, gpio, CLK)
        wait(0, gpio, CLK)
        jmp(x_dec, "e")
        nop()[H + S - L - 3]
        in_(pins, 8)                    # A in [7:4]
        wait(0, gpio, CLK)              # clk is still high: do not take it for the next word's first edge
        wrap()

    return fetch, read, write, watch


class FastCpu:
    def __init__(self, tt, half=6, late=3, lat=3, wait=4, gap=4):
        """The PIOs run on the system clock; the project's clock is that / (2 * half) within a word.
        late: how many PIO cycles after a half-clock its byte is read (see _program).
        lat, wait, gap: see _fast_programs (L, D2, G)."""
        assert 5 <= half <= 8 and 2 <= late < half
        self.tt = tt
        self.out = bytearray(10)
        self.inp = bytearray(15)
        self.stack = []                             # CALL's return addresses
        self.traps = 0
        self.unsupported = 0
        self.running = False
        gc.collect()
        self.buf = bytearray(65536)                 # the program table: 4096 entries of 8 bytes at a multiple of 32768
        addr = uctypes.addressof(self.buf)
        self.base = (addr + 0x7FFF) & ~0x7FFF
        self.table = memoryview(self.buf)[self.base - addr:self.base - addr + 32768]
        self.mbuf = bytearray(4096)                 # at a multiple of 2048: 256 memory cells, then the 256 words to copy from
        addr = uctypes.addressof(self.mbuf)
        self.mbase = (addr + 0x7FF) & ~0x7FF
        self.cells = memoryview(self.mbuf)[self.mbase - addr:self.mbase - addr + 2048]
        for b in range(256):
            v = 0xE0 | (b >> 4)
            for k in range(4):
                self.cells[1024 + 4 * b + k] = v
        self.clear()
        self.rom = None
        self.latest = array("I", [0])
        import machine
        f = machine.freq()
        rp2.PIO(1).gpio_base(Pin(16))
        rp2.PIO(2).gpio_base(Pin(16))
        self.progs = _fast_programs(half, late, lat, wait, gap)
        self.sm = rp2.StateMachine(4, self.progs[0], freq=f, out_base=Pin(UI_PIN), in_base=Pin(UO_PIN), sideset_base=Pin(CLK_PIN))
        self.sr = rp2.StateMachine(8, self.progs[1], freq=f, in_base=Pin(UO_PIN))
        self.sw = rp2.StateMachine(9, self.progs[2], freq=f, in_base=Pin(UO_PIN))
        self.sa = rp2.StateMachine(10, self.progs[3], freq=f, in_base=Pin(UO_PIN))
        self.d = [rp2.DMA() for _ in range(7)]      # a b c d x e f
        rp2.PIO(1).irq(self._trap, trigger=rp2.PIO.IRQ_SM0)

    # the memory, as the program sees it
    def clear(self):
        c = self.cells
        for i in range(1024):
            c[i] = 0xE0

    def peek(self, i):
        return self.cells[4 * i] & 15

    def poke(self, i, v):
        for k in range(4):
            self.cells[4 * i + k] = 0xE0 | (v & 15)

    def memory(self):
        return bytes(self.cells[4 * i] & 15 for i in range(256))

    def load(self, rom_path):
        """The program table: for every address, the kind of instruction and the four ui_in bytes of its word."""
        with open(rom_path, "rb") as f:
            rom = f.read()
        self.rom = rom
        n = len(rom) // 2; t = self.table; operand = 0
        for pc in range(4096):
            w = (rom[2 * pc] | (rom[2 * pc + 1] << 8)) if pc < n else 0xA0 | (pc & 15)
            kind = PLAIN; which = 0
            if operand:
                u = (w & 7) | ((w >> 3 & 7) << 8) | ((w >> 6 & 7) << 16) | ((w >> 9 & 7) << 24)
                if 0xF5 <= operand <= 0xF7:                     # CALL, RET, JPX: Python gives the address
                    kind = TRAP; which = operand - 0xF4
                operand = 0
            else:
                w &= 0xFF; u = w * 0x01010101; operand = w if w >> 4 == 0xF else 0
                if w == 0xEF: kind = LDM
                elif w == 0x9F: kind = STM
                elif w >> 4 == 0xE or (w >> 4 == 9 and w & 15 >= 4): kind = TRAP
            i = pc * 8
            t[i] = kind; t[i + 1] = which; t[i + 2] = 0; t[i + 3] = 0
            t[i + 4] = u & 0xFF; t[i + 5] = u >> 8 & 0xFF; t[i + 6] = u >> 16 & 0xFF; t[i + 7] = u >> 24 & 0xFF

    def _pc(self):
        # channel b's read address is the entry's, or 4 or 8 past it while and after it is fetched
        reg = DMA + self.d[1].channel * 0x40
        m = mem32[reg]
        if m == self.base:
            return 0                                # nothing has been fetched
        for _ in range(3):
            v = mem32[reg]
            if v > m:
                m = v
        return ((m - 1 - self.base) >> 3) & 0xFFF

    def _trap(self, pio):
        # IN or OUT is waiting to be given, or the address of a CALL, RET or JPX
        self.traps += 1
        pc = self._pc()
        if not self.running or self.table[8 * pc] != TRAP:
            return                                  # left over from a run that has been stopped
        rom = self.rom
        w = rom[2 * pc]; n = w & 15; which = self.table[8 * pc + 1]
        if which:
            if which == 1:                          # CALL: remember where to come back to
                self.stack.append((pc + 1) & 0xFFF); w |= rom[2 * pc + 1] << 8
            elif which == 2:                        # RET
                w = self.stack.pop() if self.stack else 0
            else:                                   # JPX: {A, R1, R0}
                w = ((self.latest[0] >> 28) << 8) | (((mem32[DMA + self.d[3].channel * 0x40] - self.mbase) >> 2) & 0xFF)
            self.sm.put((w & 7) | ((w >> 3 & 7) << 8) | ((w >> 6 & 7) << 16) | ((w >> 9 & 7) << 24))
            return
        if w >> 4 == 0xE:
            w = 0xE0 | (self.inp[n] & 15)
        elif n == 14:
            self.unsupported += 1                   # STN: nothing here reads {R3, R2}
        else:
            self.out[n - 4] = self.latest[0] >> 28
        self.sm.put(w * 0x01010101)

    def start(self):
        """Reset the project and let it run."""
        self.stop()
        self.tt.reset_project(True)
        self.traps = 0; self.unsupported = 0; self.latest[0] = 0; self.stack = []
        a, b, c, d, x, e, f = self.d
        reg = lambda ch: DMA + ch.channel * 0x40
        ctl = lambda ch, **k: ch.pack_ctrl(size=2, chain_to=k.pop("chain", ch).channel, **k)
        b.config(read=self.base, write=PIO1 + 0x10, count=2, trigger=False, ctrl=ctl(b, inc_read=True, inc_write=False, treq_sel=DREQ_PIO1_TX0))
        a.config(read=PIO1 + 0x20, write=reg(b) + 0x3C, count=ENDLESS, trigger=True, ctrl=ctl(a, inc_read=False, inc_write=False, treq_sel=DREQ_PIO1_RX0))
        d.config(read=self.mbase, write=PIO1 + 0x10, count=1, trigger=False, ctrl=ctl(d, inc_read=False, inc_write=False, treq_sel=DREQ_PIO1_TX0))
        c.config(read=PIO2 + 0x20, write=reg(d) + 0x3C, count=ENDLESS, trigger=True, ctrl=ctl(c, inc_read=False, inc_write=False, treq_sel=DREQ_PIO2_RX0))
        e.config(read=self.mbase + 1024, write=self.mbase, count=1, trigger=False, ctrl=ctl(e, inc_read=False, inc_write=False, treq_sel=0x3F, chain=x))
        x.config(read=PIO2 + 0x24, write=reg(e) + 0x28, count=2, trigger=True, ctrl=ctl(x, inc_read=False, inc_write=True, ring_size=3, ring_sel=True, treq_sel=DREQ_PIO2_RX0 + 1))
        f.config(read=PIO2 + 0x28, write=uctypes.addressof(self.latest), count=ENDLESS, trigger=True, ctrl=ctl(f, inc_read=False, inc_write=False, treq_sel=DREQ_PIO2_RX0 + 2))
        for s in (self.sm, self.sr, self.sw, self.sa):
            s.restart()
        self.sm.exec("nop().side(0)")               # clk low, wherever the last run was stopped: the others count its edges
        # fetch pulls by itself, and then a pull() does nothing while its shift register counts as full,
        # which it may or may not after the last run: fill it, empty it, and let the out do the pulling
        self.sm.exec("pull(noblock)"); self.sm.exec("out(null, 32)")
        self.sm.put(self.base >> 15); self.sm.exec("out(y, 32)")
        for s in (self.sr, self.sw):
            s.put(self.mbase >> 11); s.exec("pull()"); s.exec("out(y, 32)")
        self.sw.put(0xFFFFFFFF); self.sw.exec("pull()")
        self.sm.put(0xE0E0E0E0)                     # the memory cell the first instruction will not use
        self.tt.reset_project(False)
        mem32[PIO1 + 0x30] = 0xFF
        self.running = True
        self.sr.active(1); self.sw.active(1); self.sa.active(1)
        self.sm.active(1)

    def stop(self):
        self.running = False
        for s in (self.sm, self.sr, self.sw, self.sa):
            s.active(0)
        m = 0
        for ch in self.d:
            ch.active(0); m |= 1 << ch.channel
        mem32[DMA + 0x464] = m                      # CHAN_ABORT
        while mem32[DMA + 0x464] & m:               # ... which takes a moment
            pass
        for ch in self.d:
            mem32[DMA + ch.channel * 0x40 + 0x10] = 0x60000000      # and no bus error left from an earlier run (it stops a channel)
        for s in (self.sm, self.sr, self.sw, self.sa):
            while s.rx_fifo():
                s.get()
        for _ in range(10):                         # and what was on its way in to fetch: each of these
            self.sm.exec("out(null, 32)")           # empties its shift register or, if empty, takes a word
        mem32[PIO2 + 0x30] = 0xFF                   # no flag left raised

    def halted(self):
        """Is it sitting on a branch to itself?"""
        pc = self._pc(); rom = self.rom
        w = (rom[2 * pc] | (rom[2 * pc + 1] << 8)) if 2 * pc < len(rom) else 0xA0 | (pc & 15)
        return w >> 4 == 0xA and w & 15 == pc & 15

    def run(self, timeout_ms=10000):
        """From reset until it halts.  Returns the microseconds that took (to about 0.1 ms), or -1."""
        self.start()
        t0 = time.ticks_us(); seen = 0; us = -1; halted = self.halted
        while time.ticks_diff(time.ticks_us(), t0) < timeout_ms * 1000:
            if halted():
                seen += 1
                if seen == 1:
                    us = time.ticks_diff(time.ticks_us(), t0)
                if seen >= 4:
                    break
            else:
                seen = 0; us = -1
        time.sleep_ms(2)
        self.pc = self._pc()
        self.a = self.latest[0] >> 28
        self.r = ((mem32[DMA + self.d[3].channel * 0x40] - self.mbase) >> 2) & 0xFF
        self.stop()
        return us if seen >= 4 else -1

    def close(self):
        self.stop()
        rp2.PIO(1).irq(None)
        for ch in self.d:
            ch.close()
        rp2.PIO(1).remove_program(self.progs[0])
        for p in self.progs[1:]:
            rp2.PIO(2).remove_program(p)
