/* SPDX-License-Identifier: MIT */
#ifndef CMTIME_MEMORY_TIMING_H
#define CMTIME_MEMORY_TIMING_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

enum memory_stage {
    BUFFER_ALLOC,
    BUFFER_INIT,
    SEGMENT_REGISTER,
    SEGMENT_UNREGISTER,
    BUFFER_FREE,
    MEMORY_STAGE_COUNT
};

struct memory_sample {
    uint64_t duration_ns;
    bool attempted;
    bool ok;
};

struct memory_timing {
    size_t bytes;
    struct memory_sample stages[MEMORY_STAGE_COUNT];
};

static inline void record_memory_sample(struct memory_timing *timing, enum memory_stage stage,
                                        uint64_t duration_ns, bool ok)
{
    timing->stages[stage] = (struct memory_sample){
        .duration_ns = duration_ns, .attempted = true, .ok = ok
    };
}

#endif
