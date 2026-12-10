/* SPDX-License-Identifier: MIT */
#ifndef CMTIME_TOKEN_TIMING_H
#define CMTIME_TOKEN_TIMING_H

#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static inline bool token_timing_enabled(void)
{
    const char *value = getenv("UDMA_TOKEN_TIMING");
    return value != NULL && strcmp(value, "1") == 0;
}

/* Change phase before the measured work; the provider records it with each allocation. */
static inline bool token_timing_phase(const char *phase)
{
    if (token_timing_enabled() && setenv("UDMA_TOKEN_TIMING_PHASE", phase, 1) != 0) {
        perror("Set token timing phase");
        return false;
    }
    return true;
}
#endif
