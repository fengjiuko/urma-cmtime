/* SPDX-License-Identifier: MIT */
/* Exercise the benchmark and the real liburma entry points without a device. */
#include <assert.h>
#include <time.h>
#include "urma_private.h"
#include "../../src/benchmark.c"

static long delay_ns;
static urma_token_id_t token;
static urma_provider_ops_t provider = {.name = "timing_test"};

static urma_token_id_t *allocate(urma_context_t *ctx)
{
    if (delay_ns) {
        struct timespec delay = {.tv_nsec = delay_ns};
        while (nanosleep(&delay, &delay) != 0) {
            assert(errno == EINTR);
        }
    }
    token.urma_ctx = ctx;
    errno = 77;
    return &token;
}

static urma_token_id_t *allocate_ex(urma_context_t *ctx, urma_token_id_flag_t flag)
{
    assert(!flag.bs.multi_seg);
    return allocate(ctx);
}

static void measure(bool entry, bool per_jetty, unsigned int count, bool armed)
{
    urma_sysfs_dev_t sysfs = {0};
    urma_device_t device = {.sysfs_dev = &sysfs, .ops = &provider};
    urma_ops_t ops = {.alloc_token_id = allocate, .alloc_token_id_ex = allocate_ex};
    urma_context_t ctx = {.dev = &device, .ops = &ops};
    struct endpoint ep = {.context = &ctx, .segment_bytes = 4096, .seg_pre_jetty = per_jetty,
                          .token_id_entry = entry};
    struct connection *connections = calloc(count, sizeof(*connections));
    uint64_t *outer = calloc(count, sizeof(*outer));
    uint64_t *inner = calloc(count, sizeof(*inner));
    struct step_stats stats = {.samples = outer, .api_samples = armed ? inner : NULL};
    assert(connections && outer && inner && urma_cmtime_token_probe);
    assert(run_step(&ep, connections, count, ALLOC_TOKEN_ID, &stats, false));
    assert(errno == 77);
    assert(stats.succeeded == (per_jetty ? count : 1));
    assert(atomic_load(&ctx.ref.atomic_cnt) == stats.succeeded);
    for (unsigned int i = 0; i < stats.succeeded; i++) {
        assert(outer[i] >= inner[i]);
        assert(armed ? inner[i] >= (uint64_t)delay_ns : inner[i] == 0);
        printf("%d,%d,%ld,%d,%u,%" PRIu64 ",%" PRIu64 "\n",
               entry, per_jetty, delay_ns, armed, i + 1, outer[i], inner[i]);
    }
    free(inner);
    free(outer);
    free(connections);
}

int main(void)
{
    assert(urma_register_provider_ops(&provider) == 0);
    puts("entry,per_jetty,injected_ns,armed,sample,outer_ns,inner_ns");
    for (int entry = 0; entry <= 1; ++entry) {
        delay_ns = 0;
        measure(entry, false, 100, true);
        measure(entry, true, 10000, false);
        measure(entry, true, 10000, true);
        delay_ns = 8400000;
        measure(entry, true, 100, true);
    }
    assert(urma_unregister_provider_ops(&provider) == 0);
}
