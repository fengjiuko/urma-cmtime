/* SPDX-License-Identifier: MIT */
#ifndef CMTIME_CONTROL_H
#define CMTIME_CONTROL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

struct control {
    int fd;
    bool server;
    bool usable;
    uint32_t timeout_ms;
};

uint64_t now_ns(void);
int control_open(struct control *control, const char *host, const char *port);
int control_exchange(struct control *control, const void *local, void *remote, size_t size);
bool control_phase(struct control *control, uint32_t phase, bool ok);

#endif
