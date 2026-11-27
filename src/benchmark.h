/* SPDX-License-Identifier: MIT */
#ifndef CMTIME_BENCHMARK_H
#define CMTIME_BENCHMARK_H

#include <stdbool.h>
#include <stdint.h>

struct control;
struct endpoint;

enum control_stage {
    STAGE_ENDPOINT = 1,
    STAGE_ALLOCATE,
    STAGE_CREATE,
    STAGE_IMPORT,
    STAGE_BIND,
    STAGE_RECEIVE,
    STAGE_VERIFY,
    STAGE_DISCONNECT,
    STAGE_DELETE,
    STAGE_SHUTDOWN
};

bool run_round(struct control *control, struct endpoint *ep, uint32_t count,
               bool report, bool verify);

#endif
