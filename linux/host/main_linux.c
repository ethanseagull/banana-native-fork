// Entry on Linux: checks the thread slot word (tls_slot.c), then runs the Vulkan selftest (--vk-selftest [frames]), the synthetic capture (--vk-capture-test <path>), the frame
// replayer (--replay <capture> ...) or the host (the arguments dmhost takes: main.c)
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
struct ANativeWindow;
int nxhost_main(int argc, char **argv);
int nxhost_vk_selftest(struct ANativeWindow *w, int frames);
int nxhost_vk_capture_test(const char *path);
int nxhost_replay(int argc, char **argv);
void *nx_tls_slot_app_addr(void);
struct ANativeWindow *nx_linux_window(void);   // front_sdl.c
void nxhost_set_window(struct ANativeWindow *w);
int nx_linux_entry(int argc, char **argv) {
    void **tp; __asm__ volatile("mrs %0, tpidr_el0" : "=r"(tp));
    if ((void *)(tp + 2) != nx_tls_slot_app_addr()) {
        fprintf(stderr, "[RED] thread slot word: tpidr_el0 + 0x10 is %p but nx_tls_slot_app is at %p: another thread-local variable comes first, or the block is aligned above 16\n", (void *)(tp + 2), nx_tls_slot_app_addr());
        return 70;
    }
    // --replay <capture> [nxreplay's options]: the frame replayer (vka_replay.c, android/TESTING.md "Frame capture and replay"). Its --repeat runs this executable again with
    // the replayer's own arguments, so NX_LINUX_REPLAY tells those runs apart from a game's
    if (argc > 1 && !strcmp(argv[1], "--replay")) { setenv("NX_LINUX_REPLAY", "1", 1); argv[1] = argv[0]; return nxhost_replay(argc - 1, argv + 1); }
    if (getenv("NX_LINUX_REPLAY")) return nxhost_replay(argc, argv);
    // --vk-capture-test <path>: synthetic frames captured to path (vka_captest.c), for --replay to check
    if (argc > 2 && !strcmp(argv[1], "--vk-capture-test")) return nxhost_vk_capture_test(argv[2]);
    if (argc > 1 && !strcmp(argv[1], "--vk-selftest")) {
        int frames = argc > 2 ? atoi(argv[2]) : 60;
        int r = nxhost_vk_selftest(nx_linux_window(), frames);
        fprintf(stderr, "vk selftest: %d\n", r);
        return r;
    }
    struct ANativeWindow *w = nx_linux_window(); if (w) nxhost_set_window(w);
    return nxhost_main(argc, argv);
}
#undef main
int main(int argc, char **argv) { return nx_linux_entry(argc, argv); }
