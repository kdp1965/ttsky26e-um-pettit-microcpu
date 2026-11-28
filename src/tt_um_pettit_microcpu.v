/*
 * Copyright (c) 2026 Ken Pettit
 * SPDX-License-Identifier: Apache-2.0
 *
 * MicroCPU: a 4-bit accumulator CPU for a Tiny Tapeout micro tile.
 *
 * The program is outside the chip.  While clk is low uo_out is the 8-bit
 * program counter; the instruction at that address is presented on ui_in
 * (opcode in ui_in[7:4], operand n in ui_in[3:0]) and executed on the rising
 * edge.  While clk is high uo_out is {R1, R0}, the 8-bit output port.
 *
 * State: A (4), R0..R3 (4 each), carry C, zero Z, PC (8).  30 flip-flops.
 * Reset clears the PC only; a program sets the registers it uses.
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
 *     XOR r   A = A ^ r      (n = 10rr)  E BNC n   the same if not C
 *     CMP r   flags of A - r (n = 11rr)  F JMP n   PC = n * 16
 *
 * Z follows the result of every instruction 0..9 except ST.  C is the carry
 * out of an addition, the inverse of the borrow of a subtraction or compare
 * (so BC after CPI n branches when A >= n), and the bit shifted out; the
 * logic instructions, the loads and INC / DEC leave it alone.
 *
 * The program is 16 pages of 16 instructions.  A branch goes to instruction n
 * of the page it is in; one that is not taken goes to PC + 1, as every other
 * instruction does (and so from the end of a page into the next).  JMP n goes
 * to the start of page n.  A branch to itself is a halt.
 */

`default_nettype none

module tt_um_pettit_microcpu (
    input  wire [7:0] ui_in,    // the instruction at PC
    output wire [7:0] uo_out,   // clk low: PC.  clk high: {R1, R0}
    input  wire       clk,
    input  wire       rst_n
);

  wire [3:0] op = ui_in[7:4];
  wire [3:0] n  = ui_in[3:0];

  reg  [7:0]  pc;
  reg  [3:0]  a;
  reg  [15:0] rf;                 // R3..R0
  reg         c, z;

  wire [3:0] rv = rf[{n[1:0], 2'b00} +: 4];

  // The adder: x + y + ci
  wire is_imm  = (op == 4'h1) | (op == 4'h5);                  // ADI CPI
  wire is_arr  = (op == 4'h6) | ((op == 4'h7) & (n[3:2] == 2'b11));   // ADD ADC SUB SBC CMP
  wire is_inc  = (op == 4'h8) & n[3];                          // INC DEC
  wire is_shl  = (op == 4'h9) & n[1];                          // SHL RLC
  wire is_shr  = (op == 4'h9) & ~n[1];                         // SHR RRC
  wire sub_r   = (op == 4'h7) | n[3];                          // SUB SBC CMP among is_arr
  wire [3:0] x = is_inc ? rv : a;
  wire [3:0] y = is_imm ? (op[2] ? ~n : n) :
                 is_arr ? (sub_r ? ~rv : rv) :
                 is_inc ? {4{n[2]}} :
                          a;
  wire ci = is_imm ? op[2] :
            is_arr ? ((op == 4'h7) ? 1'b1 : (n[2] ? c : n[3])) :
            is_inc ? ~n[2] :
                     (n[0] & c);
  wire [4:0] sum = {1'b0, x} + {1'b0, y} + {4'b0, ci};

  // Logic: AND OR XOR with n or a register
  wire [3:0] m  = op[2] & op[1] ? rv : n;                      // 6, 7: register
  wire [1:0] lf = (op == 4'h7) ? n[3:2] : (op[1:0] - 2'd2);    // 0 and, 1 or, 2 xor
  wire [3:0] lg = (lf == 2'd0) ? (a & m) : (lf == 2'd1) ? (a | m) : (a ^ m);
  wire is_lg = (op == 4'h2) | (op == 4'h3) | (op == 4'h4) | ((op == 4'h7) & (n[3:2] != 2'b11));

  wire [3:0] res = (op == 4'h0) ? n :
                   (op == 4'h8) & ~n[3] ? rv :
                   is_lg ? lg :
                   is_shr ? {n[0] & c, a[3:1]} :
                            sum[3:0];

  wire is_cmp = (op == 4'h5) | ((op == 4'h7) & (n[3:2] == 2'b11));
  wire is_st  = (op == 4'h8) & (n[3:2] == 2'b01);
  wire is_alu = ~op[3] | (op == 4'h8) | (op == 4'h9);          // instructions 0..9
  wire wr_a   = is_alu & ~is_cmp & ~is_st & ~is_inc;
  wire wr_r   = is_st | is_inc;
  wire wr_z   = is_alu & ~is_st;
  wire wr_c   = is_imm | is_arr | (op == 4'h9);
  wire c_new  = is_shr ? a[0] : sum[4];

  // Branches
  // A BR (1010), B BZ (1011), C BNZ (1100), D BC (1101), E BNC (1110)
  wire taken = (op == 4'hA) | ((op == 4'hB) & z) | ((op == 4'hC) & ~z) | ((op == 4'hD) & c) | ((op == 4'hE) & ~c);
  wire [7:0] pc_inc  = pc + 8'd1;
  wire [7:0] pc_next = (op == 4'hF) ? {n, 4'd0} : taken ? {pc[7:4], n} : pc_inc;

  // Only the program counter is reset: a program sets what it uses.
  always @(posedge clk or negedge rst_n)
    if (!rst_n) pc <= 8'd0;
    else        pc <= pc_next;

  always @(posedge clk) begin
      if (wr_a) a <= res;
      if (wr_r) rf[{n[1:0], 2'b00} +: 4] <= is_st ? a : res;
      if (wr_z) z <= (res == 4'd0);
      if (wr_c) c <= c_new;
    end

  assign uo_out = clk ? rf[7:0] : pc;

endmodule
