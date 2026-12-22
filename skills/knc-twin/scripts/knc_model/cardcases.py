"""Kernels for comparing the multi-core model with card measurements.

Every case rebuilds a program that ran on the card as a twin kernel: the same compiled loops, the
same hint distances, the same placement of the data over the GDDR5 channels and the same cores.

The bandwidth probe (S15-68) is reproduced from its compiler output: the worker loop that walks a
run list with three cursors (the lines being read, the far hint and the near hint) and calls the
kernel once per stretch in which no cursor leaves its run, the read kernel and the no-read write
kernel. Two substitutions, both forced by the input format: the indirect call of the kernel is a
direct call, and the writer's remainder by 251 uses a two-operand multiply with a 34-bit shift
(same instruction count and classes; exact for every line of the buffer). scripts/validate_card.py holds the measured numbers with their sources, runs
the cases and prints the table.
"""
import json

from .kernel import Kernel

SCHEMA = "knc-twin.kernel/1"
LINE = 64
RUN = 62                    # lines per channel run (memory.channel_run_lines)
CHANNELS = 16
PERIOD = RUN * CHANNELS     # 992 lines: one run on every channel
DATA = PERIOD * LINE << 24  # the buffer starts here, at line 0 of a channel period
SCRATCH = 1 << 30           # per-thread stack, run list and sum
SCRATCH_STEP = 1 << 20
PATTERN = 1 << 34           # the writers' 251-line pattern table (one table, read-only, as in the probe)
PATTERN_LINES = 251
GLOBALS = 1 << 28           # the probe's globals: the buffer base and the stop flag


# -- the probe's worker loop (bwprobe.c worker(), the timed part, as compiled for the card) ----
_WORKER = """
.L675:
    testl %r8d, %r8d
    je .L685
.L802:
    movslq %r8d, %rax
    cmpq %rax, 72(%rsp)
    jnb .L687
.L686:
    leaq (%r14,%r13,8), %r15
    movl 96(%rsp), %edi
    movl 4(%r15), %r11d
    movl %r11d, %r12d
    subl %ebx, %r12d
    testl %edi, %edi
    je .L676
    movl 4(%r14,%r9,8), %eax
    subl 120(%rsp), %eax
    cmpq %r12, %rax
    jnb .L676
    movq %rax, %r12
.L676:
    movl 88(%rsp), %esi
    testl %esi, %esi
    je .L678
    movl 4(%r14,%r10,8), %eax
    subl 112(%rsp), %eax
    cmpq %r12, %rax
    jnb .L678
    movq %rax, %r12
.L678:
    movl %ebx, %eax
    movl (%r15), %edx
    addq %rax, %rdx
    movq base(%rip), %rax
    movq %rdx, %rdi
    salq $6, %rdi
    addq %rax, %rdi
    cmpl $1, 104(%rsp)
    jne .L680
    movl (%r14,%r10,8), %ecx
    movl 112(%rsp), %edx
    movl 120(%rsp), %esi
    addq %rdx, %rcx
    movl (%r14,%r9,8), %edx
    salq $6, %rcx
    addq %rsi, %rdx
    addq %rax, %rcx
    salq $6, %rdx
    movq 80(%rsp), %r8
    addq %rax, %rdx
    movq %r10, 48(%rsp)
    movq 40(%rsp), %rax
    movq %r9, 56(%rsp)
    movq %r12, %rsi
    call read_kernel
    movl 96(%rsp), %ecx
    movq 32(%rsp), %rax
    testl %ecx, %ecx
    movl 100(%rax), %r8d
    movl 4(%r15), %r11d
    movq 56(%rsp), %r9
    movq 48(%rsp), %r10
    movl %r12d, %eax
    jne .L800
.L682:
    movl 88(%rsp), %edx
    testl %edx, %edx
    jne .L801
.L683:
    addl %eax, %ebx
    cmpl %r11d, %ebx
    jb .L675
    addq $1, %r13
    xorl %ebx, %ebx
    cmpq 64(%rsp), %r13
    jb .L675
    addq $1, 72(%rsp)
    xorl %r13d, %r13d
    testl %r8d, %r8d
    jne .L802
.L685:
    movl stop_flag(%rip), %eax
    testl %eax, %eax
    je .L686
    jmp .L687
.L680:
    xorl %ecx, %ecx
    movq %r12, %rsi
    movl %r8d, 24(%rsp)
    movq %r9, 48(%rsp)
    movq %r10, 56(%rsp)
    call write_kernel
    movl 96(%rsp), %ecx
    movl 24(%rsp), %r8d
    testl %ecx, %ecx
    movq 48(%rsp), %r9
    movq 56(%rsp), %r10
    movl %r12d, %eax
    je .L682
.L800:
    addl %r12d, 120(%rsp)
    movl 120(%rsp), %edi
    cmpl 4(%r14,%r9,8), %edi
    jb .L682
    addq $1, %r9
    movl $0, 120(%rsp)
    cmpq 64(%rsp), %r9
    jb .L682
    movl 88(%rsp), %edx
    xorl %r9d, %r9d
    testl %edx, %edx
    je .L683
.L801:
    addl %eax, 112(%rsp)
    movl 112(%rsp), %ecx
    cmpl 4(%r14,%r10,8), %ecx
    jb .L683
    addq $1, %r10
    movl $0, 112(%rsp)
    cmpq 64(%rsp), %r10
    jb .L683
    xorl %r10d, %r10d
    jmp .L683
.L687:
    jmp .Lend
"""


def _read_kernel(far, near):
    """READ_KERNEL as compiled (read_both; the far hint's mnemonic and either hint are options)."""
    def hints(disp):
        d = "%d" % disp if disp else ""
        return (["    %s %s(%%rdx)" % (far, d)] if far else []) + (["    vprefetch0 %s(%%rcx)" % d] if near else [])
    t = ["read_kernel:", "    pushq %rbp", "    movq %rsp, %rbp", "    andq $-64, %rsp", "    subq $72, %rsp",
         "    movq %rsi, %r9", "    movq (%r8), %rsi", "    cmpq $3, %r9", "    movq %rsi, 8(%rsp)"]
    for i in range(1, 8):
        t += ["    movq %d(%%r8), %%rsi" % (8 * i), "    movq %%rsi, %d(%%rsp)" % (8 + 8 * i)]
    t += ["    movq %rdi, %rax", "    vmovdqa32 8(%rsp), %zmm1", "    jbe .L50", "    movl $4, %esi", ".L47:"]
    for i, reg in enumerate(("zmm0", "zmm4", "zmm3", "zmm2")):
        t += hints(64 * i) + ["    vmovaps %s(%%rax), %%%s" % ("%d" % (64 * i) if i else "", reg)]
    t += ["    vpaddd %zmm4, %zmm0, %zmm0", "    movq %rsi, %rdi", "    vpaddd %zmm3, %zmm0, %zmm0", "    addq $4, %rsi",
          "    vpaddd %zmm2, %zmm0, %zmm0", "    addq $256, %rax", "    addq $256, %rdx", "    addq $256, %rcx",
          "    vpaddd %zmm0, %zmm1, %zmm1", "    cmpq %rsi, %r9", "    jnb .L47",
          ".L46:", "    cmpq %r9, %rdi", "    jnb .L48", ".L49:"]
    t += hints(0) + ["    vmovaps (%rax), %zmm0", "    addq $1, %rdi", "    addq $64, %rax", "    addq $64, %rdx",
                     "    addq $64, %rcx", "    vpaddd %zmm0, %zmm1, %zmm1", "    cmpq %rdi, %r9", "    jne .L49",
                     ".L48:", "    vmovdqa32 %zmm1, -56(%rsp)", "    movl $1, %eax", "    kmov %eax, %k1",
                     "    vpackstorelpd %zmm1, -64(%rsp){%k1}", "    movq -64(%rsp), %rax", "    movq %rax, (%r8)"]
    for i in range(1, 8):
        t += ["    movq %d(%%rsp), %%rax" % (-56 + 8 * i) if i < 7 else "    movq (%rsp), %rax", "    movq %%rax, %d(%%r8)" % (8 * i)]
    t += ["    leave", "    ret", ".L50:", "    xorl %edi, %edi", "    jmp .L46"]
    return t


# floor(n / 251) = (n * _DIV251) >> 34 for every line number of the buffer (exact below 1.7e9)
_DIV251 = -(-(1 << 34) // PATTERN_LINES)


def _write_kernel(pattern):
    """write_ngo as compiled: a pattern line is loaded and stored with vmovnrngoaps, four lines per turn,
    in pieces that end where the 251-line pattern table ends."""
    t = ["write_kernel:", "    testq %rsi, %rsi", "    je .L106", "    movl %ecx, %ecx", "    movq $%d, %%rax" % _DIV251,
         "    movq %rsi, %r9", "    leaq (%rcx,%rdx), %rsi", "    imulq %rsi, %rax", "    movq %rax, %rcx", "    movq %rsi, %rax",
         "    sarq $63, %rax", "    sarq $34, %rcx", "    subq %rax, %rcx", "    movq %rdi, %r8", "    movq %rcx, %rax",
         "    pushq %rbp", "    salq $6, %rax", "    movq %rsp, %rbp", "    subq %rcx, %rax", "    salq $2, %rax",
         "    pushq %rbx", "    subq %rcx, %rax", "    movq %rsi, %rcx", "    subq %rax, %rcx",
         ".L97:", "    movl $251, %edi", "    subq %rcx, %rdi", "    cmpq %rdi, %r9", "    jnb .L92", "    movq %r9, %rdi",
         ".L92:", "    salq $6, %rcx", "    addq $%d, %%rcx" % pattern, "    cmpq $3, %rdi", "    jbe .L98",
         "    leaq -4(%rdi), %r10", "    movq %rcx, %rdx", "    movq %r10, %rbx", "    movq %r8, %rax", "    shrq $2, %rbx",
         "    leaq 1(%rbx), %rsi", "    salq $8, %rsi", "    addq %r8, %rsi", ".L94:"]
    for i in range(4):
        d = "%d" % (64 * i) if i else ""
        t += ["    vmovaps %s(%%rdx), %%zmm0" % d, "    vmovnrngoaps %%zmm0, %s(%%rax)" % d]
    t += ["    addq $256, %rax", "    addq $256, %rdx", "    cmpq %rsi, %rax", "    jne .L94",
          "    andq $-4, %r10", "    salq $8, %rbx", "    leaq 4(%r10), %rdx", "    leaq 256(%r8,%rbx), %r8",
          "    cmpq %rdi, %rdx", "    leaq 256(%rcx,%rbx), %rcx", "    jnb .L95",
          ".L93:", "    movq %rdi, %rsi", "    movq %r8, %rax", "    subq %rdx, %rsi", "    salq $6, %rsi", "    addq %r8, %rsi",
          ".L96:", "    vmovaps (%rcx), %zmm0", "    vmovnrngoaps %zmm0, (%rax)", "    addq $64, %rax", "    addq $64, %rcx",
          "    cmpq %rsi, %rax", "    jne .L96", "    leaq -1(%rdi), %rax", "    subq %rdx, %rax", "    salq $6, %rax",
          "    leaq 64(%r8,%rax), %r8",
          ".L95:", "    xorl %ecx, %ecx", "    subq %rdi, %r9", "    jne .L97", "    movq -8(%rbp), %rbx", "    leave", "    ret",
          ".L98:", "    xorl %edx, %edx", "    jmp .L93", ".L106:", "    ret"]
    return t


def worker_asm(role, far="vprefetch1", near=True, pattern=PATTERN):
    lines = _WORKER.strip("\n").split("\n")
    lines += _read_kernel(far, near) if role == "read" else ["read_kernel:", "    ret"]
    lines += _write_kernel(pattern) if role == "write" else ["write_kernel:", "    ret"]
    lines += [".Lend:", "    nop"]
    return "\n".join(lines) + "\n"


# -- ownership: the run list of a worker --------------------------------------------------------
def block_runs(start_line, lines):
    """Contiguous lines in 4096-line runs (give_block)."""
    return [(start_line + i, min(4096, lines - i)) for i in range(0, lines, 4096)]


def class_runs(cls, first_run, lines, skip=0, period=CHANNELS):
    """Runs of one channel class in address order (give_class, contiguous share): the class's
    runs number first_run, first_run + 1, ...; skip: lines of the first run already behind the worker
    (workers are not in step on the card)."""
    out, k = [], first_run
    while lines > 0:
        start, n = (cls + period * k) * RUN + skip, min(RUN - skip, lines)
        out.append((start, n))
        lines -= n
        skip, k = 0, k + 1
    return out


def _seek(runs, k):
    j = 0
    while k >= runs[j][1]:
        k -= runs[j][1]
        j = (j + 1) % len(runs)
    return j, k


class Builder(object):
    """Collects the threads of one case into a kernel."""
    def __init__(self, name, page_bytes=2097152, hardware_prefetcher="auto"):
        self.name = name
        self.streams = []
        self.lines = 0
        self.memory = [{"addr": GLOBALS, "u64": [DATA, 0]}]
        self.symbols = {"base": GLOBALS, "stop_flag": GLOBALS + 8}
        self._pattern_warm = False
        self.scenario = {"memory": {"type": "line_tracking", "cold_level": "memory", "tlb": "modeled",
                                    "page_bytes": page_bytes, "hardware_prefetcher": hardware_prefetcher},
                         "branch": {"type": "exit_mispredicted"}, "multicore": {}}

    def _scratch(self):
        return SCRATCH + len(self.streams) * SCRATCH_STEP

    def worker(self, core, context, role, runs, far=64, near=8, far_op="vprefetch1"):
        """A probe worker that goes through its run list once. role "read" or "write";
        runs = [(first line, lines)] relative to the buffer; far, near: hint distances in lines (0 = no hint)."""
        base = self._scratch()
        rsp, record, runlist, total = base + 0x8000, base + 0x9000, base + 0x10000, base + 0xA000
        fr, fo = _seek(runs, far) if far else (0, 0)
        nr, no = _seek(runs, near) if near else (0, 0)
        frame = [0] * 20
        frame[32 // 8] = record             # the worker record; its field at 100 is the number of passes
        frame[64 // 8] = len(runs)
        frame[72 // 8] = 0                  # passes done
        frame[80 // 8] = total              # the running sum
        frame[88 // 8] = 1 if near else 0
        frame[96 // 8] = 1 if far else 0
        frame[104 // 8] = 1 if role == "read" else 2
        frame[112 // 8] = no
        frame[120 // 8] = fo
        words = []
        for start, n in runs:
            words += [start, n]
        self.memory += [{"addr": rsp, "u64": frame}, {"addr": record + 100, "u32": [1]}, {"addr": runlist, "u32": words}]
        asm = worker_asm(role, far_op if far else None, bool(near), PATTERN)
        if role == "write" and not self._pattern_warm:
            # the table is read-only during the measurement: every core holds it in its first-level
            # cache (16 KiB of the 32). A run that started with it in memory would spend its first
            # 251 lines per core waiting for table lines and count those reads as traffic.
            self._pattern_warm = True
            self.scenario["memory"].setdefault("warm", []).append(
                {"start": PATTERN, "end": PATTERN + PATTERN_LINES * LINE, "level": "l1"})
        self.streams.append({"core": core, "context": context, "asm": asm, "init": {"registers": {
            "rsp": rsp, "r14": runlist, "r13": 0, "rbx": 0, "r9": fr, "r10": nr, "r8": 1}}})
        n = sum(k for _, k in runs)
        self.lines += n
        return n

    def chase(self, core, context, lines):
        """A pointer chase: one dependent load per line, in the given order (lines relative to the buffer)."""
        base = self._scratch()
        for here, there in zip(lines, lines[1:] + lines[:1]):
            self.memory.append({"addr": DATA + here * LINE, "u64": [DATA + there * LINE]})
        asm = "".join("    movq (%rax), %rax\n" for _ in lines[:-1])
        self.streams.append({"core": core, "context": context, "asm": asm,
                             "init": {"registers": {"rax": DATA + lines[0] * LINE, "rsp": base + 0x8000}}})

    def thread(self, core, context, asm, registers=None, memory=None, lines=0):
        """A thread from assembly text (the power demo's loops)."""
        base = self._scratch()
        regs = {"rsp": base + 0x8000}
        regs.update(registers or {})
        self.memory.extend(memory or [])
        self.streams.append({"core": core, "context": context, "asm": asm, "init": {"registers": regs}})
        self.lines += lines
        return base

    def kernel(self, multicore=None):
        sc = json.loads(json.dumps(self.scenario))
        sc["multicore"].update(multicore or {})
        raw = {"schema": SCHEMA, "name": self.name,
               "unit_of_work": {"description": "one 64-byte line", "count": max(1, self.lines)},
               "init": {"memory": self.memory, "symbols": self.symbols}, "streams": self.streams, "scenario": sc,
               "memory_default": 0, "max_steps": 400000000}
        return Kernel(raw, None)
