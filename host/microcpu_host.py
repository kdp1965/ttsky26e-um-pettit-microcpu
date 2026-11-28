# SPDX-License-Identifier: Apache-2.0
"""microcpu_host.py - the host side of tt_um_pettit_microcpu in MicroPython, for
the RP2 on a Tiny Tapeout demo board (written on the FPGA breakout, TTDBv3,
RP2350B: clk GPIO 16, ui_in GPIO 17..24, uo_out GPIO 33..40).

One PIO state machine does a whole word of the protocol: it takes 32 bits (what
to put on ui_in for each of the four clocks, low byte first), gives the four
clocks, and returns the four things the chip shows a host, low byte first:

    bits  7:0   phase 3, clk high   [5] = Z, [4] = C
    bits 15:8   phase 3, clk low    A in [7:4], the next PC[11:8] in [3:0]
    bits 23:16  phase 0, clk high   R1 in [7:4], R0 in [3:0]
    bits 31:24  phase 0, clk low    the next PC[7:0]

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
counter it reads into the address of a table entry, two DMA channels fetch
that entry into the PIO, and only the instructions that are the host's (IN,
LDM, OUT, STM) reach Python, through an interrupt.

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
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 1
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 2
        nop().side(1)[H - 2]            # the third edge: phase 3
        in_(pins, 8).side(1)            # the flags
        out(pins, 8).side(0)[H - 2]     # phase 3
        in_(pins, 8).side(0)            # A and PC[11:8]
        nop().side(1)[H - 2]            # the fourth edge: the instruction is done
        in_(pins, 8).side(1)            # R1, R0
        nop().side(0)[H - 2]
        in_(pins, 8).side(0)            # PC[7:0]
        wrap()

    @rp2.asm_pio(out_init=(rp2.PIO.OUT_LOW,) * 8, sideset_init=rp2.PIO.OUT_LOW,
                 out_shiftdir=rp2.PIO.SHIFT_RIGHT, in_shiftdir=rp2.PIO.SHIFT_RIGHT,
                 autopull=True, pull_thresh=32, autopush=True, push_thresh=32)
    def delayed():
        wrap_target()
        out(pins, 8).side(0)[H - 1]     # phase 0
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 1
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 2
        nop().side(1)[H - 1]            # the third edge: phase 3, clk high: the flags are on their way
        out(pins, 8).side(0)[S - 1]     # phase 3, clk low
        in_(pins, 8).side(0)[H - S - 1] # ... the flags arrive
        nop().side(1)[S - 1]            # the fourth edge
        in_(pins, 8).side(1)[H - S - 1] # ... A and PC[11:8]
        nop().side(0)[S - 1]
        in_(pins, 8).side(0)[H - S - 1] # ... R1, R0
        nop().side(0)[H - 1]            # PC[7:0] has all the time it needs
        in_(pins, 8).side(0)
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
        self.out = bytearray(11)
        self.inp = bytearray(15)                    # the input ports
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
        """Four clocks with the 32 bits u on ui_in, a byte a clock; returns the 32 bits read."""
        self.sm.put(u)
        return self.sm.get()

    def stream(self, stim, expect):
        """Files of 4-byte words to send, and of 8-byte (value, mask) pairs to compare with what comes back.
        Returns (words, mismatches, the first few mismatches)."""
        bad = 0; first = []; n = 0
        with open(stim, "rb") as fs, open(expect, "rb") as fe:
            while True:
                s = fs.read(4)
                if len(s) < 4:
                    break
                e = fe.read(8)
                x = self.word(int.from_bytes(s, "little"))
                v = int.from_bytes(e[:4], "little"); m = int.from_bytes(e[4:], "little")
                if (x ^ v) & m:
                    bad += 1
                    if len(first) < 5:
                        first.append((n, "%08x" % x, "%08x" % v, "%08x" % m))
                n += 1
        return n, bad, first

    def run(self, rom_path, limit=10000000):
        """Run the program (a file of 2-byte words) from reset until it halts on a branch to itself.
        The memory and the ports are here, in the host.  Returns the number of words given."""
        with open(rom_path, "rb") as f:
            rom = f.read()
        self.reset()
        st = array("I", [0, 0, 0, 0, 0])
        _loop(rom, len(rom) // 2, self.mem, self.out, self.inp, limit, st)
        self.pc, self.r, self.a, self.flags = st[0], st[1], st[2], st[3]
        return st[4]

    def close(self):
        self.sm.active(0)
        rp2.PIO(1).remove_program(self.prog)


@micropython.viper
def _loop(rom, n: int, mem, out, inp, limit: int, st):
    """Cpu.run's loop, compiled: PIO1's state machine 0 through its registers."""
    txf = ptr32(0x50300010); rxf = ptr32(0x50300020); fstat = ptr32(0x50300004)
    r16 = ptr16(rom); m = ptr8(mem); o = ptr8(out); ip = ptr8(inp); s = ptr32(st)
    pc = 0; pend = 0; r = 0; ui = 0; a = 0; x = 0; count = 0; u = 0; w = 0
    while count < limit:
        count += 1
        if pc < n:
            w = r16[pc]
        else:
            w = 0xA0 | (pc & 15)
        if pend:
            u = (w & 7) | (((w >> 3) & 7) << 8) | (((w >> 6) & 7) << 16) | (((w >> 9) & 7) << 24)
        else:
            ui = w & 0xFF
            if (ui >> 4) == 0xE:
                if (ui & 15) == 15:
                    ui = 0xE0 | (m[r] & 15)
                else:
                    ui = 0xE0 | (ip[ui & 15] & 15)
            u = ui * 0x01010101
        txf[0] = u
        while fstat[0] & 0x100:
            pass
        x = rxf[0]
        a = (x >> 12) & 15; r = (x >> 16) & 0xFF
        npc = (((x >> 8) & 15) << 8) | ((x >> 24) & 0xFF)
        halted = 0
        if pend:
            pend = 0
        else:
            if (ui >> 4) == 9 and (ui & 15) >= 4:
                if (ui & 15) == 15:
                    m[r] = a
                else:
                    o[(ui & 15) - 4] = a
            if npc == pc:
                halted = 1
            if (ui >> 4) == 0xF:
                pend = 1
        pc = npc
        if halted:
            break
    s[0] = pc; s[1] = r; s[2] = a; s[3] = (x >> 4) & 3; s[4] = count


# ---------------------------------------------------------------------------
# FastCpu: the PIO and the DMA fetch the program without the processor

PIO1 = 0x50300000
DMA = 0x50000000
DREQ_PIO1_TX0 = 8
DREQ_PIO1_RX0 = 12
ENDLESS = 0xF0000001            # RP2350: a transfer count that does not run out


def _fetch_program(half, late):
    H = half
    S = late

    @rp2.asm_pio(out_init=(rp2.PIO.OUT_LOW,) * 8, sideset_init=rp2.PIO.OUT_LOW,
                 out_shiftdir=rp2.PIO.SHIFT_RIGHT, in_shiftdir=rp2.PIO.SHIFT_LEFT,
                 autopull=True, pull_thresh=32)
    def fetch():
        # y = the table's address >> 15.  The entry for a PC is at (y << 15) | (PC << 3).
        mov(isr, y).side(0)             # after reset: PC[11:8] = 0
        in_(null, 4).side(0)
        wrap_target()
        in_(pins, 8).side(0)            # PC[7:0]
        in_(null, 3).side(0)
        push().side(0)                  # the address: DMA takes it and brings the two words of the entry
        out(x, 32).side(0)              # the first: is this one the host's?
        jmp(not_x, "go").side(0)
        irq(0).side(0)                  # yes: tell it ...
        out(null, 32).side(0)           # ... drop the table's word; the next out waits for the host's
        label("go")
        out(pins, 8).side(0)[H - 1]     # phase 0
        mov(isr, y).side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 1
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 2
        nop().side(1)[H - 1]
        out(pins, 8).side(0)[H - 1]     # phase 3
        irq(4).side(1)[S - 1]           # the fourth edge; the watcher follows it
        in_(pins, 4).side(1)[H - S - 1] # PC[11:8], read late
        nop().side(0)[15]               # clk low: PC[7:0] settles
        wrap()

    @rp2.asm_pio(in_shiftdir=rp2.PIO.SHIFT_RIGHT, autopush=True, push_thresh=16)
    def watch():
        # A and {R1, R0} after every instruction, at the same moments as the PC[11:8] above
        wrap_target()
        wait(1, irq, 4)[S - 2]
        in_(pins, 8)[H - 1]             # A in [7:4]
        in_(pins, 8)                    # R1, R0
        wrap()

    return fetch, watch


class FastCpu:
    def __init__(self, tt, half=6, late=3):
        """The PIO runs on the system clock; the project's clock is that / (2 * half) within a word.
        late (2..half-1): how many PIO cycles after a half-clock its byte is read (see _program)."""
        assert 3 <= half <= 16 and 2 <= late < half
        self.tt = tt
        self.mem = bytearray(256)
        self.out = bytearray(11)
        self.inp = bytearray(15)
        self.traps = 0
        gc.collect()
        self.buf = bytearray(65536)                 # 4096 entries of 8 bytes, at a multiple of 32768
        addr = uctypes.addressof(self.buf)
        self.base = (addr + 0x7FFF) & ~0x7FFF
        self.table = memoryview(self.buf)[self.base - addr:self.base - addr + 32768]
        self.rom = None
        self.latest = array("I", [0])
        import machine
        rp2.PIO(1).gpio_base(Pin(16))
        self.fetch, self.watch = _fetch_program(half, late)
        f = machine.freq()
        self.sm = rp2.StateMachine(4, self.fetch, freq=f, out_base=Pin(UI_PIN), in_base=Pin(UO_PIN), sideset_base=Pin(CLK_PIN))
        self.sw = rp2.StateMachine(5, self.watch, freq=f, in_base=Pin(UO_PIN))
        self.da = rp2.DMA(); self.db = rp2.DMA(); self.dc = rp2.DMA()
        rp2.PIO(1).irq(self._trap, trigger=rp2.PIO.IRQ_SM0)

    def load(self, rom_path):
        """The table: for every address, is it the host's (1 or 0), and the four ui_in bytes of its word."""
        with open(rom_path, "rb") as f:
            rom = f.read()
        self.rom = rom
        n = len(rom) // 2; t = self.table; operand = False
        for pc in range(4096):
            w = (rom[2 * pc] | (rom[2 * pc + 1] << 8)) if pc < n else 0xA0 | (pc & 15)
            flag = 0
            if operand:
                u = (w & 7) | ((w >> 3 & 7) << 8) | ((w >> 6 & 7) << 16) | ((w >> 9 & 7) << 24); operand = False
            else:
                w &= 0xFF; u = w * 0x01010101; operand = w >> 4 == 0xF
                flag = 1 if (w >> 4 == 0xE or (w >> 4 == 9 and w & 15 >= 4)) else 0
            i = pc * 8
            t[i] = flag; t[i + 1] = 0; t[i + 2] = 0; t[i + 3] = 0
            t[i + 4] = u & 0xFF; t[i + 5] = u >> 8 & 0xFF; t[i + 6] = u >> 16 & 0xFF; t[i + 7] = u >> 24 & 0xFF

    def _pc(self):
        return ((mem32[DMA + self.db.channel * 0x40] - 1 - self.base) >> 3) & 0xFFF

    def _state(self):
        s = self.latest[0]
        return (s >> 20) & 15, (s >> 24) & 0xFF      # A, {R1, R0}

    def _trap(self, pio):
        # an instruction of the host's is waiting to be given: IN, LDM, OUT or STM
        self.traps += 1
        rom = self.rom; pc = self._pc(); a, r = self._state()
        w = rom[2 * pc]; n = w & 15
        if w >> 4 == 0xE:
            w = 0xE0 | ((self.mem[r] if n == 15 else self.inp[n]) & 15)
        elif n == 15:
            self.mem[r] = a
        else:
            self.out[n - 4] = a
        self.sm.put(w * 0x01010101)

    def start(self):
        """Reset the project and let it run."""
        self.stop()
        self.tt.reset_project(True)
        self.traps = 0; self.latest[0] = 0
        b = DMA + self.db.channel * 0x40
        self.db.config(read=self.base, write=PIO1 + 0x10, count=2, trigger=False,
                       ctrl=self.db.pack_ctrl(size=2, inc_read=True, inc_write=False, treq_sel=DREQ_PIO1_TX0, chain_to=self.db.channel))
        self.da.config(read=PIO1 + 0x20, write=b + 0x3C, count=ENDLESS, trigger=True,
                       ctrl=self.da.pack_ctrl(size=2, inc_read=False, inc_write=False, treq_sel=DREQ_PIO1_RX0, chain_to=self.da.channel))
        self.dc.config(read=PIO1 + 0x24, write=uctypes.addressof(self.latest), count=ENDLESS, trigger=True,
                       ctrl=self.dc.pack_ctrl(size=2, inc_read=False, inc_write=False, treq_sel=DREQ_PIO1_RX0 + 1, chain_to=self.dc.channel))
        self.sm.restart(); self.sw.restart()
        self.sm.put(self.base >> 15); self.sm.exec("pull()"); self.sm.exec("out(y, 32)")
        self.tt.reset_project(False)
        self.sw.active(1)
        self.sm.active(1)

    def stop(self):
        self.sm.active(0); self.sw.active(0)
        for d in (self.da, self.db, self.dc):
            d.active(0)
        mem32[DMA + 0x464] = (1 << self.da.channel) | (1 << self.db.channel) | (1 << self.dc.channel)   # CHAN_ABORT
        while self.sm.rx_fifo():
            self.sm.get()
        while self.sw.rx_fifo():
            self.sw.get()

    def halted(self):
        """Is it sitting on a branch to itself?"""
        pc = self._pc(); rom = self.rom
        w = (rom[2 * pc] | (rom[2 * pc + 1] << 8)) if 2 * pc < len(rom) else 0xA0 | (pc & 15)
        return w >> 4 == 0xA and w & 15 == pc & 15

    def run(self, timeout_ms=10000):
        """From reset until it halts.  Returns the microseconds that took (to about a millisecond), or -1."""
        self.start()
        t0 = time.ticks_us(); seen = 0; us = -1
        while time.ticks_diff(time.ticks_us(), t0) < timeout_ms * 1000:
            if self.halted():
                seen += 1
                if seen == 1:
                    us = time.ticks_diff(time.ticks_us(), t0)
                if seen >= 3:
                    break
            else:
                seen = 0; us = -1
            time.sleep_ms(1)
        time.sleep_ms(2)
        self.pc = self._pc(); self.a, self.r = self._state()
        self.stop()
        return us if seen >= 3 else -1

    def close(self):
        self.stop()
        rp2.PIO(1).irq(None)
        for d in (self.da, self.db, self.dc):
            d.close()
        rp2.PIO(1).remove_program(self.fetch)
        rp2.PIO(1).remove_program(self.watch)
