; Fibonacci numbers on the 8-bit output port {R1, R0}: 1 1 2 3 5 8 ... 233, then halt.
; x = R1:R0 (the port), y = R3:R2.  Each pass: x = x + y, then y = x - y (the old x).
        LDI 0
        ST  R0
        ST  R1
        ST  R3
        LDI 1
        ST  R2          ; x = 0, y = 1
        JMP loop
        .page
loop:   LD  R0
        ADD R2
        ST  R0          ; x.lo += y.lo
        LD  R1
        ADC R3          ; x.hi + y.hi + carry
        JC  done        ; past 255
        ST  R1
        LD  R0
        SUB R2
        ST  R2          ; y.lo = x.lo - y.lo
        LD  R1
        SBC R3
        ST  R3          ; y.hi
        JMP loop
        .page
done:   LD  R0
        SUB R2
        ST  R0          ; put x.lo back, so the port holds the last number
        HALT
