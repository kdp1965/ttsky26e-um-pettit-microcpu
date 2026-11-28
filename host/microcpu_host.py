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
    cpu = microcpu_host.Cpu(tt)
    print(cpu.run("/fib.rom"))
"""
import rp2
from machine import Pin

CLK_PIN = 16
UI_PIN = 17
UO_PIN = 33


@rp2.asm_pio(out_init=(rp2.PIO.OUT_LOW,) * 8, sideset_init=rp2.PIO.OUT_LOW,
             out_shiftdir=rp2.PIO.SHIFT_RIGHT, in_shiftdir=rp2.PIO.SHIFT_RIGHT,
             autopull=True, pull_thresh=32, autopush=True, push_thresh=32)
def _word():
    wrap_target()
    out(pins, 8).side(0)        # phase 0: the instruction.  It waits here, clk low, for the next word
    nop().side(1)
    out(pins, 8).side(0)        # phase 1
    nop().side(1)
    out(pins, 8).side(0)        # phase 2
    nop().side(1)               # the third edge: phase 3
    in_(pins, 8).side(1)        # the flags
    out(pins, 8).side(0)        # phase 3
    in_(pins, 8).side(0)        # A and PC[11:8]
    nop().side(1)               # the fourth edge: the instruction is done
    in_(pins, 8).side(1)        # R1, R0
    nop().side(0)
    in_(pins, 8).side(0)        # PC[7:0]
    wrap()


class Cpu:
    def __init__(self, tt, freq=2_000_000, sm_id=4):
        self.tt = tt
        rp2.PIO(sm_id // 4).gpio_base(Pin(16))     # uo_out is above GPIO 31
        self.sm = rp2.StateMachine(sm_id, _word, freq=freq, out_base=Pin(UI_PIN), in_base=Pin(UO_PIN), sideset_base=Pin(CLK_PIN))
        self.mem = bytearray(256)
        self.out = bytearray(11)
        self.inputs = lambda p: 0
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

    def run(self, rom_path, limit=100000):
        """Run the program (a file of 2-byte words) from reset until it halts on a branch to itself.
        The memory and the ports are here, in the host.  Returns the number of words given."""
        with open(rom_path, "rb") as f:
            rom = f.read()
        n = len(rom) // 2
        mem = self.mem; out = self.out; word = self.word
        self.reset()
        pc = 0; pend = False; r = 0; ui = 0
        for count in range(1, limit + 1):
            w = (rom[2 * pc] | (rom[2 * pc + 1] << 8)) if pc < n else 0xA0 | (pc & 15)
            if pend:
                u = (w & 7) | ((w >> 3 & 7) << 8) | ((w >> 6 & 7) << 16) | ((w >> 9 & 7) << 24)
            else:
                ui = w & 0xFF
                if ui >> 4 == 0xE:
                    ui = 0xE0 | ((mem[r] if ui & 15 == 15 else self.inputs(ui & 15)) & 15)
                u = ui * 0x01010101
            x = word(u)
            a = (x >> 12) & 15; r = (x >> 16) & 0xFF
            npc = ((x >> 8 & 15) << 8) | (x >> 24)
            if not pend and ui >> 4 == 9 and ui & 15 >= 4:
                if ui & 15 == 15:
                    mem[r] = a
                else:
                    out[(ui & 15) - 4] = a
            halted = not pend and npc == pc
            pend = not pend and ui >> 4 == 0xF
            pc = npc
            if halted:
                break
        self.pc = pc; self.r = r; self.a = a; self.flags = (x >> 4) & 3
        return count
