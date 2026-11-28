; External memory, hard: for each of the 256 cells store a value and read it
; straight back (the next instruction), adding what comes back to a 4-bit
; checksum that ends on output port 0.  The values go up by 7 each time.
        LDI 0
        ADI 0           ; C = 0
        ST  R0
        ST  R1          ; pointer {R1, R0} = 0
        ST  R2          ; the value
        ST  R3          ; the checksum
loop:   LD  R2
        ADI 7
        ST  R2
        STM             ; mem[{R1, R0}] = A
        LDI 0
        LDM             ; A = mem[{R1, R0}]
        ADD R3
        ST  R3
        INC R0
        BNZ loop
        INC R1
        JNZ loop
        LD  R3
        OUT 0
        HALT
