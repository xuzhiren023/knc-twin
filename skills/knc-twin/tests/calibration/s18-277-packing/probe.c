/* S18-277 card probe: masked packing stores and unpacking loads against the rule of the ISA manual (R27 pp.349-372,
   405-428), and the cost of popcnt, lzcnt and tzcnt. One thread, no OpenMP. Lines, each flushed: PACK (one per form),
   MISS (the first two of a form), ALIGN, COST, CPU, RESULT. Exit 0 all as the manual says, 1 a difference.
   -DHOST=1 replaces the instructions by a C walk of the rule, -DHOST=2 by knc-twin 0.5.4's reading (lane i at place i). */
#define _GNU_SOURCE
#include <sched.h>
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

enum { PS, D, PD, Q };
enum { NONE, F16, U8, S8, U16, S16 };
typedef void Op(void *mem, void *reg, unsigned mask);
typedef void Loop(long turns);
#define FORMS(X) X(ps, none, PS, NONE, 4) X(ps, float16, PS, F16, 2) X(ps, uint8, PS, U8, 1) X(ps, sint8, PS, S8, 1) \
  X(ps, uint16, PS, U16, 2) X(ps, sint16, PS, S16, 2) X(d, none, D, NONE, 4) X(d, uint8, D, U8, 1) X(d, sint8, D, S8, 1) \
  X(d, uint16, D, U16, 2) X(d, sint16, D, S16, 2) X(pd, none, PD, NONE, 8) X(q, none, Q, NONE, 8)
#define COUNTS(X, op) X(op##64_chain) X(op##64_free) X(op##64_pair) X(op##32_chain) X(op##32_free) X(op##32_pair)
#define COSTS(X) X(add64_chain) X(add64_free) X(imul64_chain) COUNTS(X, popcnt) COUNTS(X, lzcnt) COUNTS(X, tzcnt)
#ifdef HOST
#define OPS(t, c) {{0, 0}, {0, 0}}
#else
#define DECLARE(t, c, T, C, z) extern Op s_##t##_##c##_l, s_##t##_##c##_h, l_##t##_##c##_l, l_##t##_##c##_h;
FORMS(DECLARE)
#define DECLARE_LOOP(n) extern Loop t_##n;
COSTS(DECLARE_LOOP)
#define OPS(t, c) {{s_##t##_##c##_l, s_##t##_##c##_h}, {l_##t##_##c##_l, l_##t##_##c##_h}}
#define COST_ROW(n) {#n, t_##n},
static const struct { const char *name; Loop *run; } costs[] = { COSTS(COST_ROW) };
static sigjmp_buf env;
static void on_signal(int s) { siglongjmp(env, s); }
#endif
static const struct form { const char *name; int type, conv, size; Op *op[2][2]; } forms[] = {
#define FORM_ROW(t, c, T, C, z) {#t " " #c, T, C, z, OPS(t, c)},
  FORMS(FORM_ROW)
};
enum { WINDOW = 320, COUNT = sizeof forms / sizeof *forms, TURNS = 20000 };
static const unsigned masks[] = {0, 1, 1 << 5, 1 << 9, 1 << 15, 0x5555, 0xAAAA, 0xFFFF, 0x00FF, 0xFF00,
                                 0x2da6, 0x5fbf, 0x6f0c, 0x1459, 0x57cc, 0xf2d6};
static unsigned char got[WINDOW] __attribute__((aligned(64))), want[WINDOW], reg[64] __attribute__((aligned(64))), keep[64];

/* Number n of a form, exact in the register and in memory; the two ways to write it. */
static int number(const struct form *f, int n)
{
  int v = n % 120 + 1;
  return (n & 1) && (f->conv == NONE || f->conv == S8 || f->conv == S16) ? -v : v;
}
static void to_register(const struct form *f, int n, unsigned char *to)
{
  int v = number(f, n);
  float s = v; double d = v; int64_t q = v;
  if (f->type >= PD) memcpy(to, f->type == PD ? (void *)&d : (void *)&q, 8);
  else memcpy(to, f->type == PS ? (void *)&s : (void *)&v, 4);
}
static void to_memory(const struct form *f, int n, unsigned char *to)
{
  int v = number(f, n), e = 0;
  if (f->conv == NONE) { to_register(f, n, to); return; }
  if (f->conv == F16) {
    while (v >> (e + 1)) e++;
    v = (e + 15) << 10 | ((v << (10 - e)) & 0x3FF);
  }
  memcpy(to, &v, f->size);
}
static void go(const struct form *f, int load, int high, unsigned char *mem, unsigned char *r, unsigned mask)
{
#ifdef HOST
  int wide = f->type >= PD ? 8 : 4, past = 0;
  unsigned char *p = high ? mem - 64 : mem;
  for (int n = 0; n < 64 / wide; n++) {
    int on = mask >> n & 1;
    if (on && past == high && load) to_register(f, (int)(p - got) / f->size, r + n * wide);
    if (on && past == high && !load) to_memory(f, n, p);
    if (on || HOST == 2) p += f->size, past |= (uintptr_t)p % 64 == 0;
  }
#else
  f->op[load][high](mem, r, mask);
#endif
}
/* The manual's rule beside what the instruction did. half 0 low, 1 high, 2 both. Returns 1 on a difference. */
static int test(const struct form *f, int load, int half, int offset, unsigned mask, int *misses)
{
  int wide = f->type >= PD ? 8 : 4, lanes = 64 / wide, start = 64 + offset;
  memset(got, 0xEE, WINDOW), memset(reg, 0x7A, 64);
  for (int i = 0; load && i < WINDOW / f->size; i++) to_memory(f, i, got + i * f->size);
  for (int n = 0; !load && n < lanes; n++) to_register(f, n, reg + n * wide);
  memcpy(want, got, WINDOW), memcpy(keep, reg, 64);
  for (int high = half == 1; high <= (half > 0); high++) {
    for (int n = 0; n < lanes; n++) {
      int at = start + __builtin_popcount(mask & ((1u << n) - 1)) * f->size;
      if (!(mask >> n & 1) || (at >= 128) != high) continue;      /* the row starts in the line 64..127 */
      if (load) to_register(f, at / f->size, keep + n * wide);
      else to_memory(f, n, want + at);
    }
    go(f, load, high, got + start + 64 * high, reg, mask);
  }
  if (!memcmp(got, want, WINDOW) && !memcmp(reg, keep, 64)) return 0;
  if ((*misses)++ < 2) {
    printf("MISS %s %s %s offset %d mask %04x got/want ", load ? "load" : "store", f->name, half == 2 ? "both" : half ? "high" : "low", offset, mask);
    for (int i = 0; i < (load ? 64 : 192); i++) printf("%02x", load ? reg[i] : got[64 + i]);
    printf(" / ");
    for (int i = 0; i < (load ? 64 : 192); i++) printf("%02x", load ? keep[i] : want[64 + i]);
    printf("\n");
  }
  return 1;
}
int main(void)
{
  volatile int bad = 0;
  setvbuf(stdout, NULL, _IOLBF, 0);
  for (int k = 0; k < 2 * COUNT; k++) {
    const struct form *f = &forms[k % COUNT];
    int cases = 0, wrong[3] = {0, 0, 0}, misses = 0;
    for (int offset = 0; offset < 64; offset += f->size)
      for (unsigned m = 0; m < sizeof masks / sizeof *masks; m++, cases++)
        for (int half = 0; half < 3; half++) wrong[half] += test(f, k >= COUNT, half, offset, masks[m], &misses);
    printf("PACK %s %s cases %d low_bad %d high_bad %d both_bad %d\n", k >= COUNT ? "load" : "store", f->name, cases, wrong[0], wrong[1], wrong[2]);
    bad += misses;
  }
#ifndef HOST
  signal(SIGSEGV, on_signal), signal(SIGBUS, on_signal);
  for (volatile int k = 0; k < 2 * COUNT; k++) {
    volatile int faults = 0;
    if (forms[k % COUNT].size == 1) continue;
    for (volatile int high = 0; high < 2; high++)
      if (sigsetjmp(env, 1)) faults++;
      else go(&forms[k % COUNT], k >= COUNT, high, got + 65 + 64 * high, reg, 0xFFFF);
    printf("ALIGN %s %s offset 1 faults %d of 2\n", k >= COUNT ? "load" : "store", forms[k % COUNT].name, faults);
    bad += faults != 2;
  }
  for (unsigned i = 0; i < sizeof costs / sizeof *costs; i++) {
    uint64_t best = ~0ull;
    for (int repeat = 0; repeat < 6; repeat++) {
      uint64_t begin = __builtin_ia32_rdtsc();
      costs[i].run(TURNS);
      uint64_t t = __builtin_ia32_rdtsc() - begin;
      if (t < best) best = t;
    }
    printf("COST %s ticks_per_instruction %.4f\n", costs[i].name, best / (64.0 * TURNS));
  }
  printf("CPU %d\n", sched_getcpu());
#endif
  printf("RESULT %s differences %d\n", bad ? "DIFFERENT" : "AS THE MANUAL", bad);
  return bad != 0;
}
