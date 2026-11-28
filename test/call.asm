; Subroutines, a computed jump and the second memory pointer.
;   - copy mem[0x00..0x0F] to mem[0x40..0x4F]: load through {R1, R0}, store through {R3, R2}
;   - before that, fill mem[0x00..0x0F] with 1, 4, 7, ... using a subroutine that adds 3,
;     itself calling one that adds 1 three times
;   - then jump through {A, R1, R0} to the end, and put 5 on output port 0
        LDI 0
        ADI 0           ; C = 0
        ST  R0
        ST  R1          ; {R1, R0} = 0x00
        ST  R2
        LDI 1
fill:   STM
        CALL add3       ; A = A + 3
        INC R0
        BNZ fill        ; sixteen cells
        LDI 4
        ST  R3          ; {R3, R2} = 0x40
        JMP copy
        .page
copy:   LDM
        STN
        INC R2
        INC R0
        BNZ copy
        LDI lo(done)    ; the address of done, a nibble at a time, in {A, R1, R0}
        ST  R0
        LDI mid(done)
        ST  R1
        LDI hi(done)
        JPX
        HALT            ; not reached
        .page
add3:   CALL add1
        CALL add1
        CALL add1
        RET
add1:   ADI 1
        RET
        .page
done:   LDI 5
        OUT 0
        HALT
