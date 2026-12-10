/* SPDX-License-Identifier: MIT */
#ifndef CMTIME_CONTROL_UB_H
#define CMTIME_CONTROL_UB_H

#include "control.h"

enum { CONTROL_UB_CHUNK_BYTES = 4096 };

int control_ub_open(struct control *control, char *device, uint32_t eid_index, const char *local_eid,
                    const char *peer_eid, uint32_t jetty_id);
int control_ub_exchange(struct control *control, const void *local, void *remote, size_t size);
bool control_ub_close(struct control *control);

#endif
