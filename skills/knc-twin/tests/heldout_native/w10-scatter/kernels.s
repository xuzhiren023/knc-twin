.text
.p2align 6
.globl char_kernel_0
.type char_kernel_0, @function
char_kernel_0:
pushq %rbp
movq %rsp, %rbp
andq $-64, %rsp
subq $1024, %rsp
xorl %ecx, %ecx
subq $1, %rdx
movl $65535, %eax
movq $1, %r8
movq $1, %r9
movq $1, %r10
vmovaps ones(%rip), %zmm31
vmovdqa32 indices(%rip), %zmm30
vmovaps %zmm31, %zmm0
vmovaps %zmm31, %zmm1
vmovaps %zmm31, %zmm2
vmovaps %zmm31, %zmm3
vmovaps %zmm31, %zmm4
vmovaps %zmm31, %zmm5
vmovaps %zmm31, %zmm6
vmovaps %zmm31, %zmm7
vmovaps %zmm31, %zmm8
vmovaps %zmm31, %zmm9
vmovaps %zmm31, %zmm10
vmovaps %zmm31, %zmm11
vmovaps %zmm31, %zmm12
vmovaps %zmm31, %zmm13
vmovaps %zmm31, %zmm14
vmovaps %zmm31, %zmm15
kmov %eax, %k1
kmov %eax, %k2
kmov %eax, %k3
kmov %eax, %k4
kmov %eax, %k5
kmov %eax, %k6
kmov %eax, %k7
vmovdqa32 indices(%rip), %zmm30
imulq $1, %rdi
.p2align 6
1:
.rept 1
kmov %eax, %k1
30:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 30b, %k1
kmov %eax, %k1
31:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 31b, %k1
kmov %eax, %k1
32:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 32b, %k1
kmov %eax, %k1
33:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 33b, %k1
kmov %eax, %k1
34:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 34b, %k1
kmov %eax, %k1
35:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 35b, %k1
kmov %eax, %k1
36:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 36b, %k1
kmov %eax, %k1
37:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 37b, %k1
kmov %eax, %k1
38:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 38b, %k1
kmov %eax, %k1
39:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 39b, %k1
kmov %eax, %k1
310:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 310b, %k1
kmov %eax, %k1
311:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 311b, %k1
kmov %eax, %k1
312:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 312b, %k1
kmov %eax, %k1
313:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 313b, %k1
kmov %eax, %k1
314:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 314b, %k1
kmov %eax, %k1
315:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 315b, %k1
kmov %eax, %k1
316:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 316b, %k1
kmov %eax, %k1
317:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 317b, %k1
kmov %eax, %k1
318:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 318b, %k1
kmov %eax, %k1
319:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 319b, %k1
kmov %eax, %k1
320:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 320b, %k1
kmov %eax, %k1
321:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 321b, %k1
kmov %eax, %k1
322:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 322b, %k1
kmov %eax, %k1
323:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 323b, %k1
kmov %eax, %k1
324:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 324b, %k1
kmov %eax, %k1
325:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 325b, %k1
kmov %eax, %k1
326:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 326b, %k1
kmov %eax, %k1
327:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 327b, %k1
kmov %eax, %k1
328:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 328b, %k1
kmov %eax, %k1
329:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 329b, %k1
kmov %eax, %k1
330:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 330b, %k1
kmov %eax, %k1
331:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 331b, %k1
.endr
subq $1, %rdi
jnz 1b

leave
ret
.size char_kernel_0, .-char_kernel_0
.p2align 6
.globl char_kernel_1
.type char_kernel_1, @function
char_kernel_1:
pushq %rbp
movq %rsp, %rbp
andq $-64, %rsp
subq $1024, %rsp
xorl %ecx, %ecx
subq $1, %rdx
movl $65535, %eax
movq $1, %r8
movq $1, %r9
movq $1, %r10
vmovaps ones(%rip), %zmm31
vmovdqa32 indices(%rip), %zmm30
vmovaps %zmm31, %zmm0
vmovaps %zmm31, %zmm1
vmovaps %zmm31, %zmm2
vmovaps %zmm31, %zmm3
vmovaps %zmm31, %zmm4
vmovaps %zmm31, %zmm5
vmovaps %zmm31, %zmm6
vmovaps %zmm31, %zmm7
vmovaps %zmm31, %zmm8
vmovaps %zmm31, %zmm9
vmovaps %zmm31, %zmm10
vmovaps %zmm31, %zmm11
vmovaps %zmm31, %zmm12
vmovaps %zmm31, %zmm13
vmovaps %zmm31, %zmm14
vmovaps %zmm31, %zmm15
kmov %eax, %k1
kmov %eax, %k2
kmov %eax, %k3
kmov %eax, %k4
kmov %eax, %k5
kmov %eax, %k6
kmov %eax, %k7
vmovdqa32 scatter(%rip), %zmm30
imulq $1, %rdi
.p2align 6
1:
.rept 1
kmov %eax, %k1
30:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 30b, %k1
kmov %eax, %k1
31:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 31b, %k1
kmov %eax, %k1
32:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 32b, %k1
kmov %eax, %k1
33:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 33b, %k1
kmov %eax, %k1
34:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 34b, %k1
kmov %eax, %k1
35:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 35b, %k1
kmov %eax, %k1
36:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 36b, %k1
kmov %eax, %k1
37:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 37b, %k1
kmov %eax, %k1
38:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 38b, %k1
kmov %eax, %k1
39:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 39b, %k1
kmov %eax, %k1
310:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 310b, %k1
kmov %eax, %k1
311:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 311b, %k1
kmov %eax, %k1
312:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 312b, %k1
kmov %eax, %k1
313:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 313b, %k1
kmov %eax, %k1
314:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 314b, %k1
kmov %eax, %k1
315:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 315b, %k1
kmov %eax, %k1
316:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 316b, %k1
kmov %eax, %k1
317:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 317b, %k1
kmov %eax, %k1
318:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 318b, %k1
kmov %eax, %k1
319:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 319b, %k1
kmov %eax, %k1
320:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 320b, %k1
kmov %eax, %k1
321:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 321b, %k1
kmov %eax, %k1
322:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 322b, %k1
kmov %eax, %k1
323:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 323b, %k1
kmov %eax, %k1
324:
vscatterdps %zmm0, (%rsi,%zmm30,4){%k1}
jknzd 324b, %k1
kmov %eax, %k1
325:
vscatterdps %zmm1, (%rsi,%zmm30,4){%k1}
jknzd 325b, %k1
kmov %eax, %k1
326:
vscatterdps %zmm2, (%rsi,%zmm30,4){%k1}
jknzd 326b, %k1
kmov %eax, %k1
327:
vscatterdps %zmm3, (%rsi,%zmm30,4){%k1}
jknzd 327b, %k1
kmov %eax, %k1
328:
vscatterdps %zmm4, (%rsi,%zmm30,4){%k1}
jknzd 328b, %k1
kmov %eax, %k1
329:
vscatterdps %zmm5, (%rsi,%zmm30,4){%k1}
jknzd 329b, %k1
kmov %eax, %k1
330:
vscatterdps %zmm6, (%rsi,%zmm30,4){%k1}
jknzd 330b, %k1
kmov %eax, %k1
331:
vscatterdps %zmm7, (%rsi,%zmm30,4){%k1}
jknzd 331b, %k1
.endr
subq $1, %rdi
jnz 1b

leave
ret
.size char_kernel_1, .-char_kernel_1
.section .rodata
.p2align 6
ones:
.rept 16
.long 0x3f800000
.endr
double_ones:
.rept 8
.quad 0x3ff0000000000000
.endr
indices:
.long 0,1,2,3,4,5,6,7,8,9,10,11,12,13,14,15
scatter:
.long 0,16,32,48,64,80,96,112,128,144,160,176,192,208,224,240
.section .note.GNU-stack,"",@progbits
