/* SPDX-License-Identifier: MIT */
#ifndef UDMA_TOKEN_TIMING_H
#define UDMA_TOKEN_TIMING_H

#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#ifndef UDMA_TT_CAPACITY
#define UDMA_TT_CAPACITY 8192
#endif

enum udma_tt_stage { UDMA_TT_TOTAL, UDMA_TT_CALLOC, UDMA_TT_UMMU, UDMA_TT_CMD, UDMA_TT_STAGES };
struct udma_tt_clock { uint64_t wall, cpu; bool valid; };
struct udma_tt_record {
    uint64_t wall[UDMA_TT_STAGES], cpu[UDMA_TT_STAGES];
    long tid;
    char phase[16];
    unsigned int attempted;
    int mode, ummu_rc, cmd_rc, result_errno;
    bool ok, clock_ok, ready;
};
struct udma_tt_scope {
    struct udma_tt_record row;
    struct udma_tt_clock start[UDMA_TT_STAGES];
    bool enabled;
};

static struct udma_tt_record udma_tt_records[UDMA_TT_CAPACITY];
static unsigned int udma_tt_used;
static bool udma_tt_enabled;
static pthread_once_t udma_tt_once = PTHREAD_ONCE_INIT;

static void udma_tt_initialize(void)
{
    const char *value = getenv("UDMA_TOKEN_TIMING");
    udma_tt_enabled = value != NULL && strcmp(value, "1") == 0;
}

static struct udma_tt_clock udma_tt_read_clock(void)
{
    struct timespec wall, cpu;
    struct udma_tt_clock result = {0};
    int saved_errno = errno;
    if (clock_gettime(CLOCK_MONOTONIC, &wall) == 0 &&
        clock_gettime(CLOCK_THREAD_CPUTIME_ID, &cpu) == 0) {
        result.wall = (uint64_t)wall.tv_sec * UINT64_C(1000000000) + (uint64_t)wall.tv_nsec;
        result.cpu = (uint64_t)cpu.tv_sec * UINT64_C(1000000000) + (uint64_t)cpu.tv_nsec;
        result.valid = true;
    }
    errno = saved_errno;
    return result;
}

static void udma_tt_start(struct udma_tt_scope *scope, enum udma_tt_stage stage)
{
    if (scope->enabled) {
        scope->row.attempted |= 1U << stage;
        scope->start[stage] = udma_tt_read_clock();
    }
}

static void udma_tt_stop(struct udma_tt_scope *scope, enum udma_tt_stage stage)
{
    if (scope->enabled) {
        struct udma_tt_clock end = udma_tt_read_clock();
        struct udma_tt_clock start = scope->start[stage];
        if (!start.valid || !end.valid || end.wall < start.wall || end.cpu < start.cpu) {
            scope->row.clock_ok = false;
        } else {
            scope->row.wall[stage] = end.wall - start.wall;
            scope->row.cpu[stage] = end.cpu - start.cpu;
        }
    }
}

static struct udma_tt_scope udma_tt_begin(int table_mode)
{
    struct udma_tt_scope scope = {0};
    int saved_errno = errno;
    (void)pthread_once(&udma_tt_once, udma_tt_initialize);
    scope.enabled = udma_tt_enabled;
    if (scope.enabled) {
        const char *phase = getenv("UDMA_TOKEN_TIMING_PHASE");
        if (phase == NULL || (strcmp(phase, "startup") != 0 && strcmp(phase, "warmup") != 0 &&
            strcmp(phase, "measure") != 0 && strcmp(phase, "verify") != 0 && strcmp(phase, "shutdown") != 0))
            phase = "unspecified";
        (void)snprintf(scope.row.phase, sizeof(scope.row.phase), "%s", phase);
        scope.row.mode = table_mode;
        scope.row.tid = syscall(SYS_gettid);
        scope.row.clock_ok = true;
        udma_tt_start(&scope, UDMA_TT_TOTAL);
    }
    errno = saved_errno;
    return scope;
}

static void udma_tt_finish(struct udma_tt_scope *scope, bool ok)
{
    int saved_errno = errno;
    if (scope->enabled) {
        unsigned int index;
        udma_tt_stop(scope, UDMA_TT_TOTAL);
        scope->row.ok = ok;
        scope->row.result_errno = saved_errno;
        index = __atomic_fetch_add(&udma_tt_used, 1, __ATOMIC_RELAXED);
        if (index < UDMA_TT_CAPACITY) {
            udma_tt_records[index] = scope->row;
            __atomic_store_n(&udma_tt_records[index].ready, true, __ATOMIC_RELEASE);
        }
    }
    errno = saved_errno;
}

/* Deferred output keeps per-call stdio outside the benchmark's measured API windows. */
static void __attribute__((destructor)) udma_tt_flush(void)
{
    unsigned int used = __atomic_load_n(&udma_tt_used, __ATOMIC_ACQUIRE);
    unsigned int count = used < UDMA_TT_CAPACITY ? used : UDMA_TT_CAPACITY;
    unsigned int incomplete = 0, clock_errors = 0;
    int saved_errno = errno;
    if (!udma_tt_enabled)
        return;
    for (unsigned int i = 0; i < count; ++i) {
        const struct udma_tt_record *row = &udma_tt_records[i];
        if (!__atomic_load_n(&row->ready, __ATOMIC_ACQUIRE)) {
            ++incomplete;
            continue;
        }
        if (!row->clock_ok)
            ++clock_errors;
        fprintf(stderr, "udma_token_timing version=1 pid=%ld tid=%ld seq=%u phase=%s mode=%s"
            " attempted=%u status=%s errno=%d ummu_rc=%d cmd_rc=%d clock_ok=%u"
            " total_wall_ns=%" PRIu64 " total_cpu_ns=%" PRIu64
            " calloc_wall_ns=%" PRIu64 " calloc_cpu_ns=%" PRIu64
            " ummu_wall_ns=%" PRIu64 " ummu_cpu_ns=%" PRIu64
            " token_cmd_wall_ns=%" PRIu64 " token_cmd_cpu_ns=%" PRIu64 "\n",
            (long)getpid(), row->tid, i + 1, row->phase, row->mode ? "table" : "entry",
            row->attempted, row->ok ? "ok" : "failed", row->result_errno,
            row->ummu_rc, row->cmd_rc, row->clock_ok,
            row->wall[0], row->cpu[0], row->wall[1], row->cpu[1],
            row->wall[2], row->cpu[2], row->wall[3], row->cpu[3]);
    }
    fprintf(stderr, "udma_token_timing_summary version=1 pid=%ld records=%u dropped=%u incomplete=%u clock_errors=%u\n",
            (long)getpid(), count - incomplete, used - count, incomplete, clock_errors);
    errno = saved_errno;
}
#endif
