/* SPDX-License-Identifier: MIT */
#include "endpoint.h"
#include "control.h"

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

enum {
    MESSAGE_SIZE = 8,
    RECEIVE_CONTEXT = 1,
    SEND_CONTEXT = 2
};

static const char client_message[MESSAGE_SIZE] = "client";
static const char server_message[MESSAGE_SIZE] = "server";

static bool urma_ok(urma_status_t status, const char *operation)
{
    if (status == URMA_SUCCESS) {
        return true;
    }
    fprintf(stderr, "%s failed (URMA status %d)\n", operation, (int)status);
    return false;
}

bool endpoint_open(struct endpoint *ep, char *device, uint32_t eid_index, uint32_t count)
{
    urma_init_attr_t init_attr = {0};
    urma_status_t init_status = urma_init(&init_attr);
    /* A UB control channel already owns the process-wide runtime. */
    ep->initialized = init_status == URMA_SUCCESS;
    if (init_status != URMA_SUCCESS && init_status != URMA_EEXIST) {
        urma_ok(init_status, "urma_init");
        return false;
    }

    urma_device_t *dev = urma_get_device_by_name(device);
    if (dev == NULL) {
        fprintf(stderr, "URMA device %s was not found\n", device);
        return false;
    }
    if (dev->type != URMA_TRANSPORT_UB || strncmp(dev->name, "udma", 4) != 0) {
        fprintf(stderr, "Select a native UDMA device (for example udma0)\n");
        return false;
    }

    urma_device_attr_t attr = {0};
    if (!urma_ok(urma_query_device(dev, &attr), "urma_query_device")) {
        return false;
    }
    if ((attr.dev_cap.trans_mode & URMA_TM_RC) == 0 || count > attr.dev_cap.max_jetty) {
        fprintf(stderr, "%s cannot provide %u RC Jettys (Jetty capacity %u)\n",
                device, count, attr.dev_cap.max_jetty);
        return false;
    }

    /* Match urma_perftest's automatic RTP priority selection. */
    unsigned int priority = 0;
    while (priority <= URMA_MAX_PRIORITY && !attr.dev_cap.priority_info[priority].tp_type.bs.rtp) {
        ++priority;
    }
    if (priority > URMA_MAX_PRIORITY) {
        fprintf(stderr, "%s has no RTP priority\n", device);
        return false;
    }

    ep->context = urma_create_context(dev, eid_index);
    if (ep->context == NULL) {
        fprintf(stderr, "urma_create_context failed for %s EID index %u (errno %d)\n",
                device, eid_index, errno);
        return false;
    }

    urma_jfc_cfg_t jfc_cfg = {.depth = 2};
    ep->jfc = urma_create_jfc(ep->context, &jfc_cfg);
    if (ep->jfc == NULL) {
        fprintf(stderr, "urma_create_jfc failed (errno %d)\n", errno);
        return false;
    }

    urma_jfr_cfg_t jfr_cfg = {
        .depth = 1,
        .trans_mode = URMA_TM_RC,
        .min_rnr_timer = URMA_TYPICAL_MIN_RNR_TIMER,
        .max_sge = 1,
        .jfc = ep->jfc
    };
    ep->jfr = urma_create_jfr(ep->context, &jfr_cfg);
    if (ep->jfr == NULL) {
        fprintf(stderr, "urma_create_jfr failed (errno %d)\n", errno);
        return false;
    }

    ep->jetty_cfg = (urma_jetty_cfg_t) {
        .flag.bs.share_jfr = 1,
        .jfs_cfg = {
            .depth = 1,
            .trans_mode = URMA_TM_RC,
            .priority = (uint8_t)priority,
            .max_sge = 1,
            .max_rsge = 1,
            .rnr_retry = URMA_TYPICAL_RNR_RETRY,
            .err_timeout = URMA_TYPICAL_ERR_TIMEOUT,
            .jfc = ep->jfc
        },
        .shared = {.jfr = ep->jfr, .jfc = ep->jfc}
    };
    printf("UDMA device %s, EID index %u, RC/RTP priority %u\n", device, eid_index, priority);
    printf("receive_queue     shared\n");
    return true;
}

bool endpoint_close(struct endpoint *ep)
{
    bool ok = true;
    if (ep->jfr != NULL) {
        ok = urma_ok(urma_delete_jfr(ep->jfr), "urma_delete_jfr");
    }
    if (ep->verify_segment != NULL) {
        /* Deleting the receive queue first also covers a timed-out posted receive. */
        if (ok) {
            uint64_t start = now_ns();
            urma_status_t status = urma_unregister_seg(ep->verify_segment);
            record_memory_sample(&ep->memory, SEGMENT_UNREGISTER, now_ns() - start,
                                 status == URMA_SUCCESS);
            ok = urma_ok(status, "urma_unregister_seg");
            if (ok) {
                ep->verify_segment = NULL;
            }
        }
    }
    if (ep->verify_segment == NULL && ep->verify_buffer != NULL) {
        uint64_t start = now_ns();
        free(ep->verify_buffer);
        record_memory_sample(&ep->memory, BUFFER_FREE, now_ns() - start, true);
        ep->verify_buffer = NULL;
    }
    if (ep->jfc != NULL) {
        ok = urma_ok(urma_delete_jfc(ep->jfc), "urma_delete_jfc") && ok;
    }
    if (ep->context != NULL) {
        ok = urma_ok(urma_delete_context(ep->context), "urma_delete_context") && ok;
    }
    if (ep->initialized) {
        ok = urma_ok(urma_uninit(), "urma_uninit") && ok;
    }
    return ok;
}

bool endpoint_prepare_verify(struct endpoint *ep, bool server)
{
    long page_size = sysconf(_SC_PAGESIZE);
    if (page_size < 2 * MESSAGE_SIZE) {
        fprintf(stderr, "Invalid page size for verification buffer\n");
        return false;
    }
    size_t size = (size_t)page_size;
    ep->memory.bytes = size;
    uint64_t start = now_ns();
    int alloc_status = posix_memalign(&ep->verify_buffer, size, size);
    record_memory_sample(&ep->memory, BUFFER_ALLOC, now_ns() - start, alloc_status == 0);
    if (alloc_status != 0) {
        fprintf(stderr, "Allocate verification buffer failed\n");
        return false;
    }

    start = now_ns();
    memset(ep->verify_buffer, 0, size);
    memcpy(ep->verify_buffer, server ? server_message : client_message, MESSAGE_SIZE);
    record_memory_sample(&ep->memory, BUFFER_INIT, now_ns() - start, true);
    urma_seg_cfg_t cfg = {
        .va = (uintptr_t)ep->verify_buffer,
        .len = size,
        .flag.bs.access = URMA_ACCESS_LOCAL_ONLY
    };
    start = now_ns();
    ep->verify_segment = urma_register_seg(ep->context, &cfg);
    int register_errno = errno;
    record_memory_sample(&ep->memory, SEGMENT_REGISTER, now_ns() - start,
                         ep->verify_segment != NULL);
    if (ep->verify_segment == NULL) {
        fprintf(stderr, "urma_register_seg failed (errno %d)\n", register_errno);
        return false;
    }

    return true;
}

bool endpoint_post_receive(struct endpoint *ep, urma_jetty_t *jetty)
{
    memset((char *)ep->verify_buffer + MESSAGE_SIZE, 0, MESSAGE_SIZE);
    urma_sge_t sge = {
        .addr = (uintptr_t)ep->verify_buffer + MESSAGE_SIZE,
        .len = MESSAGE_SIZE,
        .tseg = ep->verify_segment
    };
    urma_jfr_wr_t wr = {.src = {.sge = &sge, .num_sge = 1}, .user_ctx = RECEIVE_CONTEXT};
    urma_jfr_wr_t *bad_wr = NULL;
    return urma_ok(urma_post_jetty_recv_wr(jetty, &wr, &bad_wr), "urma_post_jetty_recv_wr");
}

bool endpoint_check_message(struct endpoint *ep, urma_jetty_t *jetty, urma_target_jetty_t *target,
                            bool server, uint32_t timeout_ms)
{
    urma_sge_t sge = {
        .addr = (uintptr_t)ep->verify_buffer,
        .len = MESSAGE_SIZE,
        .tseg = ep->verify_segment
    };
    urma_jfs_wr_t wr = {
        .opcode = URMA_OPC_SEND,
        .flag.bs.complete_enable = 1,
        .user_ctx = SEND_CONTEXT,
        .tjetty = target,
        .send.src = {.sge = &sge, .num_sge = 1}
    };
    urma_jfs_wr_t *bad_wr = NULL;
    if (!urma_ok(urma_post_jetty_send_wr(jetty, &wr, &bad_wr), "urma_post_jetty_send_wr")) {
        return false;
    }

    const struct timespec idle = {.tv_nsec = 1000000};
    const uint64_t deadline = now_ns() + timeout_ms * UINT64_C(1000000);
    bool sent = false;
    bool received = false;
    while (!(sent && received)) {
        urma_cr_t completion;
        int count = urma_poll_jfc(ep->jfc, 1, &completion);
        if (count < 0) {
            fprintf(stderr, "urma_poll_jfc failed (%d)\n", count);
            return false;
        }
        if (count == 1) {
            if (completion.status != URMA_CR_SUCCESS) {
                fprintf(stderr, "Verification completion failed (status %d)\n", completion.status);
                return false;
            }
            if (completion.flag.bs.s_r && completion.user_ctx == RECEIVE_CONTEXT &&
                completion.completion_len == MESSAGE_SIZE && !received) {
                received = true;
            } else if (!completion.flag.bs.s_r && completion.user_ctx == SEND_CONTEXT && !sent) {
                sent = true;
            } else {
                fprintf(stderr, "Unexpected verification completion\n");
                return false;
            }
        } else {
            if (now_ns() >= deadline) {
                fprintf(stderr, "Timed out waiting for URMA verification completions\n");
                return false;
            }
            nanosleep(&idle, NULL);
        }
    }

    const char *expected = server ? client_message : server_message;
    if (memcmp((const char *)ep->verify_buffer + MESSAGE_SIZE, expected, MESSAGE_SIZE) != 0) {
        fprintf(stderr, "URMA verification payload mismatch\n");
        return false;
    }
    return true;
}

/* One outstanding READ per shared completion queue, into independent scratch space. */
bool endpoint_check_read(struct endpoint *ep, urma_jetty_t *jetty, urma_target_jetty_t *target,
                         urma_target_seg_t *remote, uint64_t address, const void *expected,
                         uint32_t length, uint32_t timeout_ms)
{
    memset(ep->verify_buffer, 0, length);
    urma_sge_t src = {.addr = address, .len = length, .tseg = remote};
    urma_sge_t dst = {.addr = (uintptr_t)ep->verify_buffer, .len = length, .tseg = ep->verify_segment};
    urma_jfs_wr_t wr = {
        .opcode = URMA_OPC_READ, .flag.bs.complete_enable = 1,
        .user_ctx = SEND_CONTEXT, .tjetty = target,
        .rw.src = {.sge = &src, .num_sge = 1},
        .rw.dst = {.sge = &dst, .num_sge = 1}
    };
    urma_jfs_wr_t *bad = NULL;
    if (!urma_ok(urma_post_jetty_send_wr(jetty, &wr, &bad), "verify READ")) {
        return false;
    }
    uint64_t deadline = now_ns() + timeout_ms * UINT64_C(1000000);
    do {
        urma_cr_t cr;
        int n = urma_poll_jfc(ep->jfc, 1, &cr);
        if (n < 0) {
            return false;
        }
        if (n == 1) {
            return cr.status == URMA_CR_SUCCESS && !cr.flag.bs.s_r && cr.user_ctx == SEND_CONTEXT &&
                   memcmp(ep->verify_buffer, expected, length) == 0;
        }
    } while (now_ns() < deadline);
    fprintf(stderr, "Timed out waiting for verification READ\n");
    return false;
}
