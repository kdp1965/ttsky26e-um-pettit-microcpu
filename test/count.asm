; A 16-bit count in R3:R2:R1:R0, from 0 until it wraps: about 140,000 words, as a speed test.
        LDI 0
        ADI 0           ; C = 0: reset does not clear the flags
        ST  R0
        ST  R1
        ST  R2
        ST  R3
loop:   INC R0
        BNZ loop
        INC R1
        BNZ loop
        INC R2
        BNZ loop
        INC R3
        BNZ loop
        HALT
