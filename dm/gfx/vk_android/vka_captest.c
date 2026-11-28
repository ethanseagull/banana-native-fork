// DM_NVN_CAPTURE end to end on the Vulkan replay, without game files: dm/gfx/tests/t_capture_live.m (the Mac's) on vk_android. Two frames of synthetic records go through the
// capture hooks, the second one captured; the replayer (vka_replay.c, nxhost_replay) then replays the file and must give the same digest. The captured frame depends on what a
// capture has to carry: a render target's content from the frame before (texture readback), pool bytes the CPU wrote before the first submit and between the two submits
// (regions, block changes), a copy from a pool into the target and a buffer fill (relocated addresses), a call into a second segment, programs bound stage by stage and a
// registered texture whose memory pool was finalized. The Linux host runs it (linux/host/main_linux.c --vk-capture-test) in CI on lavapipe (.github/workflows/vk-replay.yml).
// On a device without placed maps the pool is a mapped Vulkan allocation (as vka_selftest.c does), and the replayer moves the regions into such memory as well.
#if defined(__ANDROID__)
#include "vka_capture.h"
#include "vk_android.h"
#include "../nvn/nvn_dirty.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

typedef struct { uint8_t p[4096]; size_t n; } ct_chain;
static void *ct_emit(ct_chain *c, unsigned op, size_t n) {
    size_t sz = (8 + n + 7) & ~(size_t)7; op_hdr h = {op, (uint32_t)sz}; memcpy(c->p + c->n, &h, 8); memset(c->p + c->n + 8, 0, sz - 8);
    void *r = c->p + c->n + 8; c->n += sz; return r;
}
static void ct_submit(const uint8_t *h0) {   // as nvnQueueSubmitCommands, with the capture hook
    uint64_t h = (uint64_t)(uintptr_t)h0;
    nvn_cap_submit(1, &h);
    mtl_sub_begin(); mtl_sub_index(&h, 1); mtl_exec_rest(NULL, 0); mtl_exec(h0); mtl_exec_rest(NULL, 0); mtl_sub_commit(); mtl_finish();
}
static void ct_copy_block(ct_chain *c, const tex_t *t, uint64_t src, int x, int y) {
    p_copy_b2t *b = ct_emit(c, OP_COPY_B2T, sizeof *b); b->src = src; b->tex = t; b->r = (NVNcopyRegion){x, y, 0, 16, 16, 1};
}
// Guest memory the GPU sees: placed when the device can (a pool as the game's), else a mapped Vulkan allocation. NULL when neither
static uint8_t *ct_pool(size_t n) {
    uint8_t *m = mmap(NULL, n, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    if (m == MAP_FAILED) return NULL;
    mtl_pool_add(m, n); mtl_pool_need(m, n, "the capture test");
    if (vka_addr((uintptr_t)m, n, NULL, NULL, NULL)) return m;
    mtl_pool_del(m); munmap(m, n);
    m = vka_mem_mapped(n);
    if (m) mtl_pool_add(m, n);
    return m;
}

__attribute__((visibility("default"))) int nxhost_vk_capture_test(const char *path) {
    char env[1200]; snprintf(env, sizeof env, "2:1:%s", path); setenv("DM_NVN_CAPTURE", env, 1);
    if (!vka_init()) { fprintf(stderr, "FAIL: no Vulkan device\n"); return 2; }
    size_t psz = 256 << 10; uint8_t *pool = ct_pool(psz);
    if (!pool) { fprintf(stderr, "FAIL: no guest memory the GPU sees\n"); return 2; }
    memset(pool, 0, psz); nvn_dirty_add_range(pool, psz);
    static tex_t rt; rt = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial()};
    rt.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 64, .height = 64, .depth = 1, .levels = 1, .samples = 1, .flags = NVN_TEXTURE_FLAGS_COMPRESSIBLE};
    nvn_tex_layout(&rt.d, &rt.L); mtl_tex_init(&rt);
    static ct_chain sub, f1, a, b;
    memset(&sub, 0, sizeof sub); memset(&f1, 0, sizeof f1); memset(&a, 0, sizeof a); memset(&b, 0, sizeof b);
    p_clear_buf *cb = ct_emit(&sub, OP_CLEAR_BUF, sizeof *cb); *cb = (p_clear_buf){(uint64_t)(uintptr_t)pool + 0x30000, 0x400, 0x11223344, 0}; ct_emit(&sub, OP_END, 0);
    // frame 1: the target cleared red, with a gradient block copied in (the content frame 2 starts from)
    for (int i = 0; i < 16 * 16; i++) { pool[4 * i] = (uint8_t)i; pool[4 * i + 1] = (uint8_t)(255 - i); pool[4 * i + 2] = 7; pool[4 * i + 3] = 255; }
    { p_set_rt *r = ct_emit(&f1, OP_SET_RT, sizeof *r); r->n = 1; r->color[0] = &rt; }
    { p_clear_color *c = ct_emit(&f1, OP_CLEAR_COLOR, sizeof *c); *c = (p_clear_color){0, 0xf, {1, 0, 0, 1}}; }
    ct_copy_block(&f1, &rt, (uint64_t)(uintptr_t)pool, 8, 8); ct_emit(&f1, OP_END, 0);
    ct_submit(f1.p); nvn_cap_present(&rt, NULL);
    // a texture on a pool of its own, registered, then the pool finalized as nvnMemoryPoolFinalize does and the pool object's memory reused: the ID stays registered with its
    // storage gone, and the capture must not read the dead pool object (Pokemon Scarlet on the Mac)
    static pool_t p2; size_t p2sz = 64 << 10; uint8_t *mem2 = ct_pool(p2sz);
    if (!mem2) { fprintf(stderr, "FAIL: no guest memory the GPU sees\n"); return 2; }
    p2 = (pool_t){MAGIC('P', 'O', 'O', 'L'), 0, mem2, p2sz, NULL, 0};
    static tex_t t2; t2 = (tex_t){.magic = MAGIC('T', 'E', 'X', 0), .serial = nvn_new_serial(), .pool = &p2, .mem = mem2};
    t2.d = (nvn_texdesc){.target = NVN_TEXTURE_TARGET_2D, .format = NVN_FORMAT_RGBA8, .width = 16, .height = 16, .depth = 1, .levels = 1, .samples = 1};
    nvn_tex_layout(&t2.d, &t2.L); mtl_tex_init(&t2); mtl_reg_tex(5, &t2, NULL);
    mtl_pool_del(mem2); mtl_alias_drop_pool(&p2); p2 = (pool_t){0, 0x24924924, (uint8_t *)0x2492492492497f80ull, 0x2492492492497f80ull, NULL, 2};
    // frame 2: two submits; the CPU writes the pool before each, the second copy reads what was written between them
    for (int i = 0; i < 16 * 16; i++) { pool[0x10000 + 4 * i] = 200; pool[0x10000 + 4 * i + 1] = (uint8_t)(3 * i); pool[0x10000 + 4 * i + 2] = 90; pool[0x10000 + 4 * i + 3] = 255; }
    // two programs bound to the vertex and fragment stages apart: the replay layer may make a combined program with a serial of its own, which must not take a captured serial
    static prog_t pv, pf; pv = (prog_t){.magic = MAGIC('P', 'R', 'O', 'G')}; pf = pv; pv.serial = nvn_new_serial(); pf.serial = nvn_new_serial();
    { p_bind_program *p = ct_emit(&a, OP_BIND_PROGRAM, sizeof *p); *p = (p_bind_program){&pv, 0x1}; }
    { p_bind_program *p = ct_emit(&a, OP_BIND_PROGRAM, sizeof *p); *p = (p_bind_program){&pf, 0x2}; }
    { p_set_rt *r = ct_emit(&a, OP_SET_RT, sizeof *r); r->n = 1; r->color[0] = &rt; }
    ct_copy_block(&a, &rt, (uint64_t)(uintptr_t)pool + 0x10000, 32, 8);
    { uint64_t *c = ct_emit(&a, OP_CALL, 8); *c = (uint64_t)(uintptr_t)sub.p; }
    ct_emit(&a, OP_END, 0);
    ct_submit(a.p);
    for (int i = 0; i < 16 * 16; i++) { pool[0x20000 + 4 * i] = (uint8_t)(i * 5); pool[0x20000 + 4 * i + 1] = 40; pool[0x20000 + 4 * i + 2] = (uint8_t)(255 - i); pool[0x20000 + 4 * i + 3] = 255; }
    ct_copy_block(&b, &rt, (uint64_t)(uintptr_t)pool + 0x20000, 8, 40); ct_emit(&b, OP_END, 0);
    ct_submit(b.p);
    nvn_cap_present(&rt, NULL);
    mtl_finish();
    uint64_t unmapped = 0; int st = vcap_result(&unmapped);
    if (st <= 0) { fprintf(stderr, "FAIL: capture %s\n", st ? "incomplete" : "not written"); return 1; }
    if (unmapped) { fprintf(stderr, "FAIL: %llu addresses outside every pool (the finalized pool's object read)\n", (unsigned long long)unmapped); return 1; }
    uint32_t fill; memcpy(&fill, pool + 0x30000, 4);
    if (fill != 0x11223344) { fprintf(stderr, "FAIL: the called segment's buffer fill did not run (%08x)\n", fill); return 1; }
    printf("vk capture test: frame 2 captured to %s\n", path);
    return 0;
}
#endif
