// Depth and stencil stores of the Vulkan replay's draw passes (vka_draw.c rp_begin, DM_VK_DS_STORE; docs/reference/rendering.md "Depth stored after passes that
// only read it"). A pass that loads its depth or stencil attachment and whose draws never write it stores it with VK_ATTACHMENT_STORE_OP_NONE: the image keeps what it
// held, and a tiler skips writing the tile's depth back to memory at the pass end (a 2304x1296 D32 target is 12 MB a store). Vulkan's rule for STORE_OP_NONE: the
// contents are untouched when nothing wrote the attachment in the pass, undefined when something did. So the store op has to be right for every draw the pass will
// hold, and it is chosen when the pass begins, before those draws are known.
//   - vkds_writes: whether a draw with this depth / stencil state may write the attachment.
//   - vkds_ahead: a look-ahead in replay order from the draw the pass opens for, to the record that would end the pass, for a draw that may write it or a depth clear.
// The look-ahead only saves passes: a draw it did not reach that writes the attachment ends the pass first (vka_draw.c draw_body), and so does a depth / stencil clear
// inside it (vka_rp_clear). A walk that stops early answers for the draws it saw; one that cannot tell (a corrupt record, lists nested too deep, too long) says "writes".
// Header only, for t_android_dsstore (dm/host/tests).
#pragma once
#include <stdint.h>
#include <string.h>
#include "../nvn/nvn_obj.h"

// What a draw sets that decides a depth / stencil write: the bound depth-stencil state, the stencil write masks (front, back) and rasterizer discard
typedef struct { ds_st ds; uint32_t wm[2]; int rd; } vkds_state;

// A face's stencil writes: a write mask and an operation other than KEEP (NVN_STENCIL_OP_KEEP is 1; 0, unset, is taken as KEEP too, as vka_draw.c's SOP does)
static inline int vkds_face_writes(uint32_t fail, uint32_t zfail, uint32_t zpass, uint32_t wm) { return wm && (fail > 1 || zfail > 1 || zpass > 1); }
// Whether the draw may write the depth (hd: the pass has a depth attachment being decided) or the stencil (hs). Vulkan writes depth only with the depth test on
// (vka_draw.c sets depth writes as dt && dw). No fragments under rasterizer discard: no writes
static inline int vkds_writes(const vkds_state *s, int hd, int hs) {
    if (s->rd) return 0;
    if (hd && s->ds.dt && s->ds.dw) return 1;
    return hs && s->ds.st && (vkds_face_writes(s->ds.fail_f, s->ds.zfail_f, s->ds.zpass_f, s->wm[0]) || vkds_face_writes(s->ds.fail_b, s->ds.zfail_b, s->ds.zpass_b, s->wm[1]));
}
// The state records that change it, as vka_draw.c vka_state_op applies them
static inline void vkds_apply(vkds_state *s, uint32_t op, const void *a) {
    switch (op) {
    case OP_BIND_STATE: { p_bind_state b; memcpy(&b, a, sizeof b); if (b.kind == 5) memcpy(&s->ds, b.bytes, sizeof s->ds); break; }
    case OP_STENCIL: { p_stencil b; memcpy(&b, a, sizeof b); for (int f = 0; f < 2; f++) if ((b.face & (1 << f)) && b.which == 1) s->wm[f] = (uint32_t)b.mask; break; }
    case OP_RAST_DISCARD: { p_rast_discard b; memcpy(&b, a, sizeof b); s->rd = b.on; break; }
    default: break;
    }
}
// Records the replay takes with the pass left open: state, scissor and viewport records, counters, colour clears of its targets (vkCmdClearAttachments in the pass),
// inline uniform updates (deferred in an open pass, vka_draw.c DM_VK_UB_DEFER; one that is not ends the pass, and going on past it only makes the answer more cautious)
static inline int vkds_passes(uint32_t op) {
    switch (op) {
    case OP_BEGIN: case OP_SCISSOR: case OP_COPY_STRIDE: case OP_REPORT_COUNTER: case OP_RESET_COUNTER: case OP_FENCE_SYNC: case OP_VIEWPORTS: case OP_DEPTH_RANGE:
    case OP_BIND_PROGRAM: case OP_BIND_STATE: case OP_BIND_VATTR: case OP_BIND_VSTREAM: case OP_BIND_VBUF: case OP_BIND_VBUF1: case OP_BIND_UBO: case OP_BIND_UBO_SMALL:
    case OP_BIND_SSBO: case OP_BIND_TEX: case OP_BIND_TEX1: case OP_BIND_SAMP: case OP_BIND_IMG: case OP_STENCIL: case OP_POLY_OFFSET: case OP_SET_TEX_POOL:
    case OP_SET_SAMP_POOL: case OP_BLEND_COLOR: case OP_DEPTH_CLAMP: case OP_TF_BIND: case OP_TF_STATE: case OP_DEPTH_BOUNDS: case OP_RAST_DISCARD: case OP_VP_SWIZZLE:
    case OP_PRIM_RESTART: case OP_ALPHA_REF: case OP_PUSH_CONST: case OP_CLEAR_COLOR: case OP_UPDATE_UB: case OP_DRAW_TEX: return 1;
    default: return 0;
    }
}
enum { VKDS_NONE, VKDS_WRITE, VKDS_UNKNOWN };   // vkds_ahead's answer: no write ahead, a write (or a depth clear) ahead, cannot tell
enum { VKDS_NRET = 17, VKDS_LIMIT = 20000 };
// The pass's targets against a SET_RT record ahead: the same ones keep the pass open (vka_draw.c rt_same)
typedef int (*vkds_same_fn)(const void *set_rt, void *ctx);
// p: the record after the draw the pass opens for; ret / nret: the return points of the lists that called the one p is in (vka_exec.c g_xret), innermost last;
// st: the state as it is at that draw; cross: game barriers are taken inside the pass (DM_VK_BAR_KEEP), so the walk goes on past them
static inline int vkds_ahead(const uint8_t *p, const uint8_t *const *ret0, int nret, vkds_state st, int hd, int hs, int cross, vkds_same_fn same, void *ctx) {
    const uint8_t *ret[VKDS_NRET];
    if (nret < 0 || nret > VKDS_NRET) return VKDS_UNKNOWN;
    if (nret) memcpy(ret, ret0, sizeof ret[0] * (size_t)nret);
    for (int guard = 0; guard < VKDS_LIMIT; guard++) {
        op_hdr h; memcpy(&h, p, sizeof h); const void *a = p + 8;
        if (h.op == OP_END) { if (!nret) return VKDS_NONE; p = ret[--nret]; continue; }   // (the submission's end ends the pass)
        if (h.size < 8 || (h.size & 7)) return VKDS_UNKNOWN;
        if (h.op == OP_JUMP) { memcpy(&p, a, sizeof p); continue; }
        if (h.op == OP_CALL) { if (nret == VKDS_NRET) return VKDS_UNKNOWN; ret[nret++] = p + h.size; memcpy(&p, a, sizeof p); continue; }
        switch (h.op) {
        case OP_DRAW: case OP_DRAW_IDX: if (vkds_writes(&st, hd, hs)) return VKDS_WRITE; break;
        case OP_CLEAR_DS: return VKDS_WRITE;   // a clear of the bound depth / stencil: inside the pass when the targets are the same
        case OP_SET_RT: if (!same(a, ctx)) return VKDS_NONE; break;
        case OP_BARRIER: if (!cross) return VKDS_NONE; break;
        default: if (!vkds_passes(h.op)) return VKDS_NONE; vkds_apply(&st, h.op, a); break;
        }
        p += h.size;
    }
    return VKDS_UNKNOWN;
}
