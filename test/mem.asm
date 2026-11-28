; External memory.  Fill mem[0..31] with 3, 8, 13, ... (add 5 each time, 4 bits),
; then add the 32 nibbles up and put the 8-bit sum on output ports 0 (low) and 1.
        LDI 0
        ST  R0
        ST  R1          ; pointer {R1, R0} = 0
        LDI 3
        ST  R2          ; the value
fill:   LD  R2
        STM             ; mem[{R1, R0}] = A
        ADI 5
        ST  R2
        INC R0
        BNZ fill        ; until R0 wraps to 0
        INC R1
        LD  R1
        CPI 2
        BNZ fill        ; two rows of 16
        JMP sum
        .page
sum:    LDI 0
        ST  R0
        ST  R1          ; pointer = 0
        ST  R2
        ST  R3          ; sum = R3:R2
add:    LDM             ; A = mem[{R1, R0}]
        ADD R2
        ST  R2
        LDI 0
        ADC R3
        ST  R3
        INC R0
        BNZ add
        INC R1
        LD  R1
        CPI 2
        JNZ add
        LD  R2
        OUT 0
        LD  R3
        OUT 1
        HALT
