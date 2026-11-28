; Subroutines and a computed jump, without the second pointer: fill mem[0x00..0x0F] with
; 1, 4, 7, ... through a subroutine two calls deep, then jump through {A, R1, R0} and put
; 5 on output port 0.
        LDI 0
        ADI 0           ; C = 0
        ST  R0
        ST  R1          ; {R1, R0} = 0x00
        LDI 1
fill:   STM
        CALL add3       ; A = A + 3
        INC R0
        BNZ fill        ; sixteen cells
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
