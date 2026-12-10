/* SPDX-License-Identifier: MIT */
#ifndef CMTIME_ENDPOINT_H
#define CMTIME_ENDPOINT_H

#include "memory_timing.h"

#include <urma_api.h>

struct endpoint {
    bool initialized;
    urma_context_t *context;
    urma_jfc_t *jfc;
    urma_jfr_t *jfr;
    urma_jetty_cfg_t jetty_cfg;
    urma_token_t token;
    urma_target_seg_t *verify_segment;
    void *verify_buffer;
    struct memory_timing memory;
    bool tp_aware;
    bool seg_pre_jetty;
    bool token_id_entry;
    uint32_t segment_bytes;
};

static inline const char *token_id_mode(uint32_t segment_bytes, bool entry)
{
    return segment_bytes == 0 ? "none" : entry ? "entry" : "table";
}

bool endpoint_open(struct endpoint *ep, char *device, uint32_t eid_index, uint32_t count);
bool endpoint_close(struct endpoint *ep);
bool endpoint_post_receive(struct endpoint *ep, urma_jetty_t *jetty, bool server);
bool endpoint_check_message(struct endpoint *ep, urma_jetty_t *jetty, urma_target_jetty_t *target,
                            bool server, uint32_t timeout_ms);

#endif
