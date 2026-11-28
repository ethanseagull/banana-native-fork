// Depth and stencil stores of the Vulkan replay's passes (dm/gfx/vk_android/vka_dsstore.h): which draws may write the depth or stencil attachment, and the look-ahead
// from the draw a pass opens for to the record that ends it. Then random record streams: the answer is the same whatever calls and jumps the stream is cut into, and a
// "no write" answer is checked against a plain walk of the flattened stream (soundness: STORE_OP_NONE only when no draw before the pass's end may write)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../../gfx/vk_android/vka_dsstore.h"

static int fails;
#define CHECK(c, ...) do { if (!(c)) { fails++; printf("FAIL %s:%d: ", __FILE__, __LINE__); printf(__VA_ARGS__); printf("\n"); } } while (0)

// ---------- Record streams ----------
typedef struct { uint64_t w[4096]; uint32_t n; } stream;   // n in bytes; records are 8-aligned as hle_nvn.c writes them
static uint8_t *at(stream *s, uint32_t off) { return (uint8_t *)s->w + off; }
static uint32_t put(stream *s, uint32_t op, const void *a, uint32_t len) {
    uint32_t off = s->n, size = 8 + ((len + 7) & ~7u);
    if (off + size > sizeof s->w) { printf("stream full\n"); exit(2); }
    op_hdr h = {op, size}; memcpy(at(s, off), &h, 8); memset(at(s, off + 8), 0, size - 8); if (len) memcpy(at(s, off + 8), a, len);
    s->n += size; return off;
}
static ds_st dss(int dt, int dw, int st, int zpass) {
    ds_st d; memset(&d, 0, sizeof d); d.dt = (uint64_t)dt; d.dw = (uint64_t)dw; d.st = (uint64_t)st;
    d.fail_f = d.zfail_f = d.fail_b = d.zfail_b = 1; d.zpass_f = d.zpass_b = (uint64_t)zpass;   // 1: NVN's KEEP
    return d;
}
static void bind_ds(stream *s, ds_st d) { p_bind_state b; memset(&b, 0, sizeof b); b.kind = 5; memcpy(b.bytes, &d, sizeof d); put(s, OP_BIND_STATE, &b, sizeof b); }
static void wmask(stream *s, int face, int m) { p_stencil b = {face, 0, m, 0, 1}; put(s, OP_STENCIL, &b, sizeof b); }
static void discard(stream *s, int on) { p_rast_discard b = {on}; put(s, OP_RAST_DISCARD, &b, sizeof b); }
static void draw(stream *s) { uint8_t z[16] = {0}; put(s, OP_DRAW, z, sizeof z); }
static void draw_idx(stream *s) { uint8_t z[16] = {0}; put(s, OP_DRAW_IDX, z, sizeof z); }
static void set_rt(stream *s, int which) { p_set_rt r; memset(&r, 0, sizeof r); r.n = 1; r.depth = (const tex_t *)(uintptr_t)(0x1000 * (which + 1)); put(s, OP_SET_RT, &r, sizeof r); }
static void op0(stream *s, uint32_t op) { uint8_t z[8] = {0}; put(s, op, z, sizeof z); }
static uint32_t jump(stream *s, uint32_t op, const void *to) { uint64_t t = (uint64_t)(uintptr_t)to; return put(s, op, &t, 8); }
static void end(stream *s) { put(s, OP_END, NULL, 0); }

// The pass's targets: depth texture 0x1000 (set_rt(s, 0))
static int same(const void *set_rt, void *ctx) { p_set_rt r; memcpy(&r, set_rt, sizeof r); (void)ctx; return r.depth == (const tex_t *)(uintptr_t)0x1000; }
static vkds_state st0(void) { vkds_state s; memset(&s, 0, sizeof s); s.ds = dss(1, 0, 0, 1); s.wm[0] = s.wm[1] = 0xff; return s; }
static int ahead(stream *s, vkds_state st, int hd, int hs, int cross) { return vkds_ahead(at(s, 0), NULL, 0, st, hd, hs, cross, same, NULL); }

// ---------- Which draws write ----------
static void t_writes(void) {
    vkds_state s; memset(&s, 0, sizeof s);
    s.ds = dss(1, 1, 0, 1); CHECK(vkds_writes(&s, 1, 0), "depth test and write: writes depth");
    CHECK(!vkds_writes(&s, 0, 1), "a depth write is not a stencil write");
    s.ds = dss(0, 1, 0, 1); CHECK(!vkds_writes(&s, 1, 1), "depth write without the depth test: Vulkan writes nothing");
    s.ds = dss(1, 0, 0, 1); CHECK(!vkds_writes(&s, 1, 1), "depth test only: no write");
    s.ds = dss(1, 1, 0, 1); s.rd = 1; CHECK(!vkds_writes(&s, 1, 1), "rasterizer discard: no fragments, no write"); s.rd = 0;
    s.ds = dss(0, 0, 1, 3); s.wm[0] = 0xff; CHECK(vkds_writes(&s, 0, 1), "stencil test, REPLACE on pass, write mask: writes stencil");
    CHECK(!vkds_writes(&s, 1, 0), "a stencil write is not a depth write");
    s.wm[0] = 0; s.wm[1] = 0; CHECK(!vkds_writes(&s, 0, 1), "write masks 0: no stencil write");
    s.wm[1] = 0x0f; s.ds.zpass_f = 1; CHECK(vkds_writes(&s, 0, 1), "back face writes with its own mask");
    s.ds = dss(0, 0, 1, 1); s.wm[0] = s.wm[1] = 0xff; CHECK(!vkds_writes(&s, 0, 1), "every operation KEEP: no stencil write");
    s.ds.zfail_b = 0; CHECK(!vkds_writes(&s, 0, 1), "an unset operation (0) is KEEP");
    s.ds.fail_b = 2; CHECK(vkds_writes(&s, 0, 1), "ZERO on fail writes");
    s.ds = dss(0, 0, 0, 3); CHECK(!vkds_writes(&s, 0, 1), "stencil operations without the stencil test: no write");
}

// ---------- The look-ahead ----------
static stream g_s1, g_s2;
static stream *fresh(stream *s) { s->n = 0; return s; }
static void t_ahead(void) {
    vkds_state s0 = st0();
    { stream *s = fresh(&g_s1); draw(s); draw_idx(s); end(s); CHECK(ahead(s, s0, 1, 1, 1) == VKDS_NONE, "read-only draws to the submission's end"); }
    { stream *s = fresh(&g_s1); draw(s); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s); CHECK(ahead(s, s0, 1, 0, 1) == VKDS_WRITE, "a later draw writes depth"); }
    { stream *s = fresh(&g_s1); draw(s); bind_ds(s, dss(1, 1, 0, 1)); end(s); CHECK(ahead(s, s0, 1, 0, 1) == VKDS_NONE, "a write state bound, no draw after it"); }
    { stream *s = fresh(&g_s1); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s); CHECK(ahead(s, s0, 0, 1, 1) == VKDS_NONE, "a depth write when only stencil is asked about"); }
    { stream *s = fresh(&g_s1); set_rt(s, 1); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s); CHECK(ahead(s, s0, 1, 0, 1) == VKDS_NONE, "other targets end the pass first"); }
    { stream *s = fresh(&g_s1); set_rt(s, 0); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s); CHECK(ahead(s, s0, 1, 0, 1) == VKDS_WRITE, "the same targets again keep the pass"); }
    { stream *s = fresh(&g_s1); op0(s, OP_BARRIER); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s);
      CHECK(ahead(s, s0, 1, 0, 1) == VKDS_WRITE, "a barrier taken inside the pass: the walk goes on");
      CHECK(ahead(s, s0, 1, 0, 0) == VKDS_NONE, "barriers end the pass (DM_VK_BAR_KEEP=0): the walk stops"); }
    { stream *s = fresh(&g_s1); draw(s); op0(s, OP_CLEAR_DS); end(s); CHECK(ahead(s, s0, 1, 0, 1) == VKDS_WRITE, "a depth clear in the pass writes"); }
    { stream *s = fresh(&g_s1); op0(s, OP_CLEAR_COLOR); op0(s, OP_UPDATE_UB); op0(s, OP_SCISSOR); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s);
      CHECK(ahead(s, s0, 1, 0, 1) == VKDS_WRITE, "colour clears, inline updates and scissors leave the pass open"); }
    static const uint32_t enders[] = {OP_DISPATCH, OP_COPY_B2B, OP_COPY_T2T, OP_CLEAR_TEX, OP_CLEAR_BUF, OP_WAIT_EVENT, OP_RENDER_COND, OP_SIGNAL_EVENT};
    for (size_t i = 0; i < sizeof enders / sizeof *enders; i++) {
        stream *s = fresh(&g_s1); op0(s, enders[i]); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s);
        CHECK(ahead(s, s0, 1, 0, 1) == VKDS_NONE, "op %u ends the walk", enders[i]);
    }
    { stream *s = fresh(&g_s1); discard(s, 1); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s); CHECK(ahead(s, s0, 1, 0, 1) == VKDS_NONE, "rasterizer discard set ahead");
      stream *t = fresh(&g_s2); discard(t, 1); discard(t, 0); bind_ds(t, dss(1, 1, 0, 1)); draw(t); end(t); CHECK(ahead(t, s0, 1, 0, 1) == VKDS_WRITE, "rasterizer discard set and cleared"); }
    { stream *s = fresh(&g_s1); bind_ds(s, dss(1, 0, 1, 3)); wmask(s, 3, 0); draw(s); end(s); CHECK(ahead(s, s0, 0, 1, 1) == VKDS_NONE, "stencil writes with both masks 0");
      stream *t = fresh(&g_s2); bind_ds(t, dss(1, 0, 1, 3)); wmask(t, 3, 0); wmask(t, 2, 0xff); draw(t); end(t); CHECK(ahead(t, s0, 0, 1, 1) == VKDS_WRITE, "the back face's mask set again"); }
    { vkds_state w = s0; w.ds = dss(1, 1, 0, 1); stream *s = fresh(&g_s1); draw(s); end(s); CHECK(ahead(s, w, 1, 0, 1) == VKDS_WRITE, "the state at the draw already writes"); }
    // Calls and jumps: a called list's state carries over; the walk returns from the list it starts in
    { stream *s = fresh(&g_s1); uint32_t c = jump(s, OP_CALL, NULL); draw(s); end(s); uint32_t sub = s->n; bind_ds(s, dss(1, 1, 0, 1)); end(s);
      uint64_t t = (uint64_t)(uintptr_t)at(s, sub); memcpy(at(s, c + 8), &t, 8);
      CHECK(ahead(s, s0, 1, 0, 1) == VKDS_WRITE, "state bound in a called list, drawn after it"); }
    { stream *s = fresh(&g_s1); draw(s); end(s); uint32_t outer = s->n; bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s);
      const uint8_t *ret[1] = {at(s, outer)};
      CHECK(vkds_ahead(at(s, 0), ret, 1, s0, 1, 0, 1, same, NULL) == VKDS_WRITE, "a write after the called list returns");
      CHECK(vkds_ahead(at(s, 0), ret, 0, s0, 1, 0, 1, same, NULL) == VKDS_NONE, "the same list at the top: its end is the submission's"); }
    { stream *s = fresh(&g_s1); uint32_t j = jump(s, OP_JUMP, NULL); bind_ds(s, dss(1, 1, 0, 1)); draw(s); end(s); uint32_t to = s->n; draw(s); end(s);
      uint64_t t = (uint64_t)(uintptr_t)at(s, to); memcpy(at(s, j + 8), &t, 8);
      CHECK(ahead(s, s0, 1, 0, 1) == VKDS_NONE, "a jump passes over the records after it"); }
    // Cannot tell: a corrupt record, a loop, lists nested too deep
    { stream *s = fresh(&g_s1); op_hdr h = {OP_DRAW, 4}; memcpy(at(s, 0), &h, 8); s->n = 8; CHECK(ahead(s, s0, 1, 0, 1) == VKDS_UNKNOWN, "a record shorter than its header"); }
    { stream *s = fresh(&g_s1); uint32_t j = jump(s, OP_JUMP, NULL); uint64_t t = (uint64_t)(uintptr_t)at(s, j); memcpy(at(s, j + 8), &t, 8);
      CHECK(ahead(s, s0, 1, 0, 1) == VKDS_UNKNOWN, "a jump to itself"); }
    { stream *s = fresh(&g_s1); uint32_t c = jump(s, OP_CALL, NULL); end(s); uint64_t t = (uint64_t)(uintptr_t)at(s, c); memcpy(at(s, c + 8), &t, 8);
      CHECK(ahead(s, s0, 1, 0, 1) == VKDS_UNKNOWN, "a list that calls itself"); }
    { const uint8_t *ret[VKDS_NRET + 1] = {0}; stream *s = fresh(&g_s1); end(s);
      CHECK(vkds_ahead(at(s, 0), ret, VKDS_NRET + 1, s0, 1, 0, 1, same, NULL) == VKDS_UNKNOWN, "more return points than the replay keeps"); }
}

// ---------- Random streams ----------
// A flat list of records; kinds: draw, write state, read state, stencil masks, discard on/off, same / other targets, barrier, depth clear, dispatch, colour clear
enum { K_DRAW, K_WRITE, K_READ, K_SWRITE, K_MASK0, K_MASKF, K_DISC1, K_DISC0, K_RT_SAME, K_RT_OTHER, K_BAR, K_CLEAR_DS, K_DISPATCH, K_CLEAR_C, K_N };
static void emit(stream *s, int k) {
    switch (k) {
    case K_DRAW: draw(s); break;                         case K_WRITE: bind_ds(s, dss(1, 1, 0, 1)); break;
    case K_READ: bind_ds(s, dss(1, 0, 0, 1)); break;     case K_SWRITE: bind_ds(s, dss(1, 0, 1, 3)); break;
    case K_MASK0: wmask(s, 3, 0); break;                 case K_MASKF: wmask(s, 3, 0xff); break;
    case K_DISC1: discard(s, 1); break;                  case K_DISC0: discard(s, 0); break;
    case K_RT_SAME: set_rt(s, 0); break;                 case K_RT_OTHER: set_rt(s, 1); break;
    case K_BAR: op0(s, OP_BARRIER); break;               case K_CLEAR_DS: op0(s, OP_CLEAR_DS); break;
    case K_DISPATCH: op0(s, OP_DISPATCH); break;         case K_CLEAR_C: op0(s, OP_CLEAR_COLOR); break;
    }
}
// The reference: the flat list walked as the replay would run the pass, with the state applied by hand (not through vkds_apply)
static int reference(const int *k, int n, int hd, int hs, int cross) {
    int dt = 1, dw = 0, st = 0, zp = 1, wm = 0xff, rd = 0;
    for (int i = 0; i < n; i++) switch (k[i]) {
        case K_DRAW: if (!rd && ((hd && dt && dw) || (hs && st && wm && zp > 1))) return VKDS_WRITE; break;
        case K_WRITE: dt = 1; dw = 1; st = 0; zp = 1; break;   case K_READ: dt = 1; dw = 0; st = 0; zp = 1; break;
        case K_SWRITE: dt = 1; dw = 0; st = 1; zp = 3; break;  case K_MASK0: wm = 0; break; case K_MASKF: wm = 0xff; break;
        case K_DISC1: rd = 1; break; case K_DISC0: rd = 0; break;
        case K_RT_SAME: case K_CLEAR_C: break;                 case K_RT_OTHER: case K_DISPATCH: return VKDS_NONE;
        case K_BAR: if (!cross) return VKDS_NONE; break;       case K_CLEAR_DS: return VKDS_WRITE;
    }
    return VKDS_NONE;
}
static uint64_t rng = 0x9e3779b97f4a7c15ull;
static uint32_t rnd(uint32_t n) { rng ^= rng << 13; rng ^= rng >> 7; rng ^= rng << 17; return (uint32_t)(rng % n); }
// The same list cut at random into a top list and called lists (a call per piece, each piece its own list ending in OP_END), with jumps over gaps
static void build_cut(stream *s, const int *k, int n) {
    uint32_t fix[256]; int nfix = 0; int piece_start[64], piece_end[64], np = 0;
    for (int i = 0; i < n;) { int len = 1 + (int)rnd(4); if (i + len > n) len = n - i; piece_start[np] = i; piece_end[np++] = i + len; i += len; }
    uint32_t calls[64];
    for (int p = 0; p < np; p++) {
        if (rnd(3) == 0) { for (int i = piece_start[p]; i < piece_end[p]; i++) emit(s, k[i]); calls[p] = UINT32_MAX; }
        else calls[p] = jump(s, OP_CALL, NULL);
        if (rnd(4) == 0) { uint32_t j = jump(s, OP_JUMP, NULL); fix[nfix++] = j; op0(s, OP_DISPATCH); fix[nfix++] = s->n; }   // a jump over a record that would end the walk
    }
    end(s);
    for (int f = 0; f < nfix; f += 2) { uint64_t t = (uint64_t)(uintptr_t)at(s, fix[f + 1]); memcpy(at(s, fix[f] + 8), &t, 8); }
    for (int p = 0; p < np; p++) if (calls[p] != UINT32_MAX) {
        uint32_t sub = s->n; for (int i = piece_start[p]; i < piece_end[p]; i++) emit(s, k[i]); end(s);
        uint64_t t = (uint64_t)(uintptr_t)at(s, sub); memcpy(at(s, calls[p] + 8), &t, 8);
    }
}
static void t_random(void) {
    static stream flat, cut; int runs = 0;
    for (int it = 0; it < 20000; it++) {
        int k[48], n = 1 + (int)rnd(48);
        for (int i = 0; i < n; i++) k[i] = (int)rnd(K_N);
        int hd = (int)rnd(2), hs = (int)rnd(2), cross = (int)rnd(2); if (!hd && !hs) hd = 1;
        flat.n = 0; for (int i = 0; i < n; i++) emit(&flat, k[i]); end(&flat);
        cut.n = 0; build_cut(&cut, k, n);
        int want = reference(k, n, hd, hs, cross), a = ahead(&flat, st0(), hd, hs, cross), b = ahead(&cut, st0(), hd, hs, cross);
        CHECK(a == want, "flat stream %d: look-ahead %d, reference %d", it, a, want);
        CHECK(b == want, "cut stream %d: look-ahead %d, reference %d", it, b, want);
        runs++;
        if (fails > 20) break;
    }
    printf("random streams: %d\n", runs);
}

int main(void) {
    t_writes();
    t_ahead();
    t_random();
    if (fails) { printf("t_android_dsstore: %d FAILED\n", fails); return 1; }
    printf("t_android_dsstore: ok\n");
    return 0;
}
