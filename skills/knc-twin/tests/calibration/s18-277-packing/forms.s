# S18-277: one function per form of the packing store and the unpacking load, and the timed bit-count loops.
	.text
.macro BEGIN name
	.p2align 6
	.globl \name
	.type \name, @function
\name:
.endm
# void s_TYPE_CONV_HALF(void *mem, void *reg, unsigned mask) stores zmm1 = *reg at mem under k1 = mask;
# void l_TYPE_CONV_HALF(same) loads zmm1 from mem on top of *reg and writes it back to *reg.
.macro HALF half, type, conv, mod
	BEGIN s_\type\()_\conv\()_\half
	kmov %edx, %k1
	vmovdqa32 (%rsi), %zmm1
	vpackstore\half\type %zmm1\mod, (%rdi){%k1}
	ret
	BEGIN l_\type\()_\conv\()_\half
	kmov %edx, %k1
	vmovdqa32 (%rsi), %zmm1
	vloadunpack\half\type (%rdi)\mod, %zmm1{%k1}
	vmovdqa32 %zmm1, (%rsi)
	ret
.endm
.macro FORM type, conv, mod
	HALF l, \type, \conv, "\mod"
	HALF h, \type, \conv, "\mod"
.endm
	.irp type, ps, d, pd, q
	FORM \type, none
	.endr
	.irp conv, uint8, sint8, uint16, sint16
	FORM ps, \conv, "{\conv}"
	FORM d, \conv, "{\conv}"
	.endr
	FORM ps, float16, "{float16}"

# void t_NAME(long turns): 64 instructions per turn. chain: each reads the last result. free: eight results nothing
# waits for. pair: every second instruction is an add that reads no count.
.macro LOOP name, times, body:vararg
	BEGIN t_\name
	pushq %rbx
	movl $5, %eax
	movl $5, %ecx
	.p2align 6
1:	.rept \times
	\body
	.endr
	decq %rdi
	jnz 1b
	popq %rbx
	ret
.endm
.macro EACH op, src, regs:vararg
	.irp to, \regs
	\op %\src, %\to
	.endr
.endm
.macro WITHADD op, src, regs:vararg
	.irp to, \regs
	\op %\src, %\to
	addq %rcx, %r8
	.endr
.endm
	LOOP add64_chain, 64, addq %rax, %rax
	LOOP add64_free, 8, EACH addq, rcx, rax, rdx, rsi, rbx, r8, r9, r10, r11
	LOOP imul64_chain, 64, imulq %rax, %rax
	.irp op, popcnt, lzcnt, tzcnt
	LOOP \op\()64_chain, 64, \op\()q %rax, %rax
	LOOP \op\()64_free, 8, EACH \op\()q, rcx, rax, rdx, rsi, rbx, r8, r9, r10, r11
	LOOP \op\()64_pair, 8, WITHADD \op\()q, rcx, rax, rdx, rsi, rbx
	LOOP \op\()32_chain, 64, \op\()l %eax, %eax
	LOOP \op\()32_free, 8, EACH \op\()l, ecx, eax, edx, esi, ebx, r8d, r9d, r10d, r11d
	LOOP \op\()32_pair, 8, WITHADD \op\()l, ecx, eax, edx, esi, ebx
	.endr
	.section .note.GNU-stack,"",@progbits
