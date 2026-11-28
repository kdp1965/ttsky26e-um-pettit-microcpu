/*
 * Copyright (c) 2026 Ken Pettit
 * SPDX-License-Identifier: Apache-2.0
 *
 * MicroCPU: a bit-serial 4-bit accumulator CPU for a Tiny Tapeout micro tile.
 *
 * State: A (4), R0..R3 (4 each), carry C, zero Z, PC (12).  The program, 4096
 * words, is outside the chip: a host presents the word at PC on ui_in.
 *
 * An instruction takes four clocks, the least significant bit first.  Every
 * register rotates one bit a clock, and the PC three, so that after the four
 * they are back in place; no flip-flop needs a hold mux.  The phase counts
 * the clocks 0..3 and is 0 after reset.
 *
 * ui_in: opcode in [7:4], operand n in [3:0], held for the four clocks.
 *
 *   0 LDI n   A = n                      8 LD  r   A = r           (n = 00rr)
 *   1 ADI n   A = A + n                    ST  r   r = A           (n = 01rr)
 *   2 ANI n   A = A & n                    INC r   r = r + 1       (n = 10rr)
 *   3 ORI n   A = A | n                    DEC r   r = r - 1       (n = 11rr)
 *   4 XRI n   A = A ^ n                  9 SHR     A = A >> 1      (n = xx00)
 *   5 CPI n   flags of A - n               RRC     A = {C, A} >> 1 (n = xx01)
 *   6 ADD r   A = A + r      (n = 00rr)    SHL     A = A << 1      (n = xx10)
 *     ADC r   A = A + r + C  (n = 01rr)    RLC     A = {A, C}      (n = xx11)
 *     SUB r   A = A - r      (n = 10rr)  A BR  n   PC[3:0] = n
 *     SBC r   A = A - r - !C (n = 11rr)  B BZ  n   the same if Z
 *   7 AND r   A = A & r      (n = 00rr)  C BNZ n   the same if not Z
 *     OR  r   A = A | r      (n = 01rr)  D BC  n   the same if C
 *     XOR r   A = A ^ r      (n = 10rr)  E IN  n   A = ui_in[3:0]: see below
 *     CMP r   flags of A - r (n = 11rr)  F JMP n   PC = the next word, if condition n
 *
 * Opcode 9 with n = 4..15 does nothing in the chip.  Those twelve codes, and
 * IN, are how a program reaches the host, which sees A, R1 and R0 after every
 * instruction (below):
 *   E n   IN  p   n = 0..14: the host puts input port p on ui_in[3:0]
 *   E F   LDM     the host puts mem[{R1, R0}] there
 *   9 n   OUT p   n = 4 + p, p = 0..9: the host takes A as output port p
 *   9 E   STN     the host does mem[{R3, R2}] = A
 *   9 F   STM     the host does mem[{R1, R0}] = A
 * So {R1, R0} is a pointer into 256 nibbles of memory kept by the host, and
 * {R3, R2} a second one for stores.
 *
 * Z follows the result of every instruction 0..9 except ST, and of IN.  C is
 * the carry out of an addition, the inverse of the borrow of a subtraction
 * or compare (BC after CPI n branches when A >= n), and the bit shifted out;
 * the logic instructions, the loads and INC / DEC leave it alone.
 *
 * BR, BZ, BNZ and BC go to word n of the 16-word page they are in; a branch
 * to itself is a halt.  JMP is two words: the second is a 12-bit address,
 * which the host presents three bits a clock on ui_in[2:0], bits 2:0 first.
 * Its conditions: n = 0 always, 1 if Z, 2 if not Z, 3 if C, 4 if not C, and
 * 5, 6, 7 always too.  The address word is consumed whether or not the jump
 * is taken.  Those last three are jumps for the host to give a meaning to,
 * since it is the host that supplies the address:
 *   F 5   CALL    the host remembers the address after the address word
 *   F 6   RET     the host gives the address it remembered last
 *   F 7   JPX     the host gives the address {A, R1, R0}
 *
 * uo_out, for the host (phase 3 is the last clock of an instruction):
 *   phase 1, clk high   {R3, R2} as they were before this instruction; if it
 *                       writes one of them, that one's bit 0 is already the new
 *   phase 3, clk high   [4] = C and [5] = Z as they will be after this instruction
 *   phase 3, clk low    [3:0] = PC[11:8] of the next instruction, [7:4] = A as
 *                       it will be after this one
 *   phase 0, clk high   {R1, R0}
 *   phase 0, clk low    PC[7:0]
 * At other times it shows the registers and the PC as they rotate.
 *
 * Reset clears the PC, the phase and the JMP state; a program sets the
 * registers and flags it uses.
 */

`default_nettype none

module tt_um_pettit_microcpu (
    input  wire [7:0] ui_in,
    output wire [7:0] uo_out,
    input  wire       clk,
    input  wire       rst_n
);

  wire [3:0] op = ui_in[7:4];
  wire [3:0] n  = ui_in[3:0];

  reg  [1:0]  ph;                  // which bit this clock works on
  reg  [11:0] pc;
  reg  [3:0]  a, r0, r1, r2, r3;
  reg         c, z;
  reg         k, kp;               // the carries of the ALU and of the PC increment, between clocks
  reg         pend, jt;            // this word is a JMP's address; and the jump is taken

  wire first = (ph == 2'd0);
  wire last  = (ph == 2'd3);
  wire run   = ~pend;

  wire       nb = n[ph];                                       // this clock's bit of the operand
  wire [1:0] rs = n[1:0];
  wire       rb = rs[1] ? (rs[0] ? r3[0] : r2[0]) : (rs[0] ? r1[0] : r0[0]);

  // The adder, a bit a clock: x + y + carry
  wire is_ldi  = (op == 4'h0) | (op == 4'hE);                  // LDI IN
  wire is_imm  = (op == 4'h1) | (op == 4'h5);                  // ADI CPI
  wire is_arr  = (op == 4'h6) | ((op == 4'h7) & (n[3:2] == 2'b11));   // ADD ADC SUB SBC CMP
  wire is_inc  = (op == 4'h8) & n[3];                          // INC DEC
  wire is_sh   = (op == 4'h9) & (n[3:2] == 2'b00);             // the shifts; 9 with n >= 4 is for the host
  wire is_shr  = is_sh & ~n[1];                                // SHR RRC
  wire sub_r   = (op == 4'h7) | n[3];                          // SUB SBC CMP among is_arr
  wire x   = is_inc ? rb : a[0];
  wire y   = is_imm ? (op[2] ? ~nb : nb) :
             is_arr ? (sub_r ? ~rb : rb) :
             is_inc ? n[2] :
                      a[0];                                    // SHL RLC: A + A
  wire ci0 = is_imm ? op[2] :
             is_arr ? ((op == 4'h7) ? 1'b1 : (n[2] ? c : n[3])) :
             is_inc ? ~n[2] :
                      (n[0] & c);
  wire ci  = first ? ci0 : k;
  wire s   = x ^ y ^ ci;
  wire co  = (x & y) | (ci & (x ^ y));

  // Logic: AND OR XOR with n or a register
  wire       m  = op[2] & op[1] ? rb : nb;
  wire [1:0] lf = (op == 4'h7) ? n[3:2] : (op[1:0] - 2'd2);    // 0 and, 1 or, 2 xor
  wire       lg = (lf == 2'd0) ? (a[0] & m) : (lf == 2'd1) ? (a[0] | m) : (a[0] ^ m);
  wire is_lg = (op == 4'h2) | (op == 4'h3) | (op == 4'h4) | ((op == 4'h7) & (n[3:2] != 2'b11));

  // Shift right: the result bit is the next bit up, and at the end C or 0
  wire sh = last ? (n[0] & c) : a[1];

  wire res = is_ldi ? nb :
             (op == 4'h8) & ~n[3] ? rb :
             is_lg  ? lg :
             is_shr ? sh :
                      s;

  wire is_cmp = (op == 4'h5) | ((op == 4'h7) & (n[3:2] == 2'b11));
  wire is_st  = (op == 4'h8) & (n[3:2] == 2'b01);
  wire is_alu = ~op[3] | (op == 4'h8) | is_sh | (op == 4'hE);
  wire wr_a   = run & is_alu & ~is_cmp & ~is_st & ~is_inc;
  wire wr_r   = run & (is_st | is_inc);
  wire wr_z   = run & is_alu & ~is_st;
  wire wr_c   = run & (is_imm | is_arr | is_sh);
  wire rin    = is_st ? a[0] : res;
  wire [3:0] a_next = {wr_a ? res : a[0], a[3:1]};
  wire z_next = wr_z ? ((first | z) & ~res) : z;               // zero so far
  wire c_next = (wr_c & last) ? (is_shr ? k : co) : c;

  // Branches and jumps
  wire is_br  = (op == 4'hA) | (op == 4'hB) | (op == 4'hC) | (op == 4'hD);
  wire is_jmp = (op == 4'hF);
  wire [2:0] sel  = is_jmp ? n[2:0] : {1'b0, ~op[1], op[0]};  // A B C D -> 0 1 2 3
  wire cond = (sel == 3'd0) | ((sel == 3'd1) & z) | ((sel == 3'd2) & ~z) | ((sel == 3'd3) & c) | ((sel == 3'd4) & ~c)
            | (sel[2] & (sel[1] | sel[0]));                    // 5, 6, 7: CALL RET JPX

  // The PC, three bits a clock: + 1, or the page branch, or the JMP address
  wire [3:0] inc    = {1'b0, pc[2:0]} + {3'b0, first | kp};
  wire [2:0] br_ins = (ph == 2'd0) ? n[2:0] : (ph == 2'd1) ? {pc[2:1], n[3]} : pc[2:0];
  wire [2:0] ins    = pend ? (jt ? ui_in[2:0] : inc[2:0]) :
                      (is_br & cond) ? br_ins : inc[2:0];

  always @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      ph <= 2'd0; pc <= 12'd0; pend <= 1'b0;
    end else begin
      ph <= ph + 2'd1;
      pc <= {ins, pc[11:3]};
      if (last) pend <= run & is_jmp;
    end

  always @(posedge clk) begin
    a  <= a_next;
    r0 <= {wr_r & (rs == 2'd0) ? rin : r0[0], r0[3:1]};
    r1 <= {wr_r & (rs == 2'd1) ? rin : r1[0], r1[3:1]};
    r2 <= {wr_r & (rs == 2'd2) ? rin : r2[0], r2[3:1]};
    r3 <= {wr_r & (rs == 2'd3) ? rin : r3[0], r3[3:1]};
    k  <= is_shr ? (first ? a[0] : k) : co;
    kp <= inc[3];
    z  <= z_next;
    c  <= c_next;
    if (run) jt <= cond;
  end

  wire [7:0] low = last ? {a_next, ins, pc[11]} : pc[7:0];
  // after the first clock a register is one place round: bit 0 is at the top
  wire [7:0] high = last ? {r1[3:2], z_next, c_next, r0} :
                    (ph == 2'd1) ? {r3[2:0], r3[3], r2[2:0], r2[3]} : {r1, r0};
  assign uo_out = clk ? high : low;

endmodule
