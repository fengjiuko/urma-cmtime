/* SPDX-License-Identifier: MIT */
#include "control_ub.h"

#include <urma_api.h>

#include <arpa/inet.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

enum {
    MESSAGE_SIZE = CONTROL_UB_CHUNK_BYTES,
    SEND_SLOT = 0,
    FIRST_RECV_SLOT = 1,
    RECV_SLOTS = 2,
    HANDSHAKE_SLOT = 3,
    BUFFER_SLOTS = 4
};

struct control_ub {
    bool initialized;
    urma_context_t *context;
    urma_jfc_t *send_jfc;
    urma_jfc_t *recv_jfc;
    urma_jfr_t *jfr;
    urma_jetty_t *jetty;
    urma_target_jetty_t *peer;
    urma_target_seg_t *segment;
    unsigned char *buffer;
};

static bool urma_ok(urma_status_t status, const char *operation)
{
    if (status == URMA_SUCCESS) {
        return true;
    }
    fprintf(stderr, "UB control %s failed (URMA status %d, errno %d)\n",
            operation, (int)status, errno);
    return false;
}

static int poll_completion(urma_jfc_t *jfc, urma_cr_t *completion, uint64_t deadline)
{
    while (now_ns() < deadline) {
        int count = urma_poll_jfc(jfc, 1, completion);
        if (count < 0) {
            fprintf(stderr, "UB control urma_poll_jfc failed (%d)\n", count);
            return -1;
        }
        if (count == 1) {
            if (completion->status != URMA_CR_SUCCESS) {
                fprintf(stderr, "UB control completion failed (status %d, receive %u)\n",
                        completion->status, completion->flag.bs.s_r);
                return -1;
            }
            return 0;
        }
    }
    fprintf(stderr, "Timed out waiting for UB control completion\n");
    return -1;
}

static bool post_receive(struct control_ub *ub, unsigned int slot, uint32_t size)
{
    urma_sge_t sge = {
        .addr = (uintptr_t)ub->buffer + slot * MESSAGE_SIZE,
        .len = size,
        .tseg = ub->segment
    };
    urma_jfr_wr_t wr = {.src = {.sge = &sge, .num_sge = 1}, .user_ctx = slot};
    urma_jfr_wr_t *bad = NULL;
    return urma_ok(urma_post_jetty_recv_wr(ub->jetty, &wr, &bad), "post receive");
}

static int send_message(struct control_ub *ub, const void *data, uint32_t size, uint64_t deadline)
{
    memcpy(ub->buffer, data, size);
    urma_sge_t sge = {.addr = (uintptr_t)ub->buffer, .len = size, .tseg = ub->segment};
    urma_jfs_wr_t wr = {
        .opcode = URMA_OPC_SEND,
        .flag.bs.place_order = URMA_STRONG_ORDER,
        .flag.bs.complete_enable = 1,
        .user_ctx = SEND_SLOT,
        .tjetty = ub->peer,
        .send.src = {.sge = &sge, .num_sge = 1}
    };
    urma_jfs_wr_t *bad = NULL;
    if (!urma_ok(urma_post_jetty_send_wr(ub->jetty, &wr, &bad), "post send")) {
        return -1;
    }
    urma_cr_t completion;
    if (poll_completion(ub->send_jfc, &completion, deadline) != 0) {
        return -1;
    }
    if (completion.flag.bs.s_r || completion.user_ctx != SEND_SLOT) {
        fprintf(stderr, "Unexpected UB control send completion\n");
        return -1;
    }
    return 0;
}

static int receive_message(struct control_ub *ub, void *data, uint32_t size, uint64_t deadline)
{
    urma_cr_t completion;
    if (poll_completion(ub->recv_jfc, &completion, deadline) != 0) {
        return -1;
    }
    if (!completion.flag.bs.s_r || completion.user_ctx < FIRST_RECV_SLOT ||
        completion.user_ctx >= FIRST_RECV_SLOT + RECV_SLOTS ||
        completion.completion_len != size ||
        completion.remote_id.id != ub->peer->id.id ||
        memcmp(completion.remote_id.eid.raw, ub->peer->id.eid.raw, URMA_EID_SIZE) != 0) {
        fprintf(stderr, "Unexpected UB control receive completion or message length\n");
        return -1;
    }
    unsigned int slot = (unsigned int)completion.user_ctx;
    memcpy(data, ub->buffer + slot * MESSAGE_SIZE, size);
    return post_receive(ub, slot, MESSAGE_SIZE) ? 0 : -1;
}

static bool import_peer(struct control_ub *ub, const urma_jetty_id_t *id)
{
    urma_rjetty_t remote = {
        .jetty_id = *id,
        .trans_mode = URMA_TM_RM,
        .type = URMA_JETTY,
        .tp_type = URMA_CTP
    };
    urma_token_t token = {.token = 0xABCDEF};
    ub->peer = urma_import_jetty(ub->context, &remote, &token);
    if (ub->peer == NULL) {
        fprintf(stderr, "UB control import peer Jetty failed (errno %d)\n", errno);
        return false;
    }
    return true;
}

static bool create_resources(struct control_ub *ub, struct memory_timing *memory,
                             char *device_name, uint32_t eid_index,
                             const char *local_eid,
                             uint32_t local_jetty_id)
{
    urma_eid_t eid;
    if (local_eid != NULL && urma_str_to_eid(local_eid, &eid) != 0) {
        fprintf(stderr, "Invalid local management EID %s\n", local_eid);
        return false;
    }
    urma_init_attr_t init_attr = {0};
    if (!urma_ok(urma_init(&init_attr), "urma_init")) {
        return false;
    }
    ub->initialized = true;
    urma_device_t *device = local_eid != NULL ? urma_get_device_by_eid(eid, URMA_TRANSPORT_UB)
                                             : urma_get_device_by_name(device_name);
    if (device == NULL || device->type != URMA_TRANSPORT_UB ||
        strncmp(device->name, "udma", 4) != 0) {
        fprintf(stderr, "Management endpoint requires a native UDMA device (requested %s)\n",
                device_name);
        return false;
    }
    urma_device_attr_t attr = {0};
    if (!urma_ok(urma_query_device(device, &attr), "query device")) {
        return false;
    }
    if (!(attr.dev_cap.trans_mode & URMA_TM_RM)) {
        fprintf(stderr, "Management device does not support RM\n");
        return false;
    }
    unsigned int priority = 0;
    while (priority <= URMA_MAX_PRIORITY && !attr.dev_cap.priority_info[priority].tp_type.bs.ctp) {
        ++priority;
    }
    if (priority > URMA_MAX_PRIORITY) {
        fprintf(stderr, "Management device has no CTP priority\n");
        return false;
    }

    uint32_t eid_count = 0;
    urma_eid_info_t *eids = urma_get_eid_list(device, &eid_count);
    if (eids == NULL) {
        fprintf(stderr, "Read management device EIDs failed\n");
        return false;
    }
    bool found = false;
    for (uint32_t i = 0; i < eid_count; ++i) {
        bool matches = local_eid != NULL
                           ? memcmp(eid.raw, eids[i].eid.raw, URMA_EID_SIZE) == 0
                           : eids[i].eid_index == eid_index;
        if (matches) {
            eid_index = eids[i].eid_index;
            found = true;
            break;
        }
    }
    urma_free_eid_list(eids);
    if (!found) {
        if (local_eid != NULL) {
            fprintf(stderr, "Local management EID is absent from the device EID table\n");
        } else {
            fprintf(stderr, "EID index %u is absent from device %s\n", eid_index, device_name);
        }
        return false;
    }
    ub->context = urma_create_context(device, eid_index);
    if (ub->context == NULL) {
        fprintf(stderr, "Create UB control context failed (errno %d)\n", errno);
        return false;
    }

    /* Separate CQs retain early next-message receives while waiting for SEND. */
    urma_jfc_cfg_t send_cq = {.depth = 1};
    urma_jfc_cfg_t recv_cq = {.depth = BUFFER_SLOTS};
    ub->send_jfc = urma_create_jfc(ub->context, &send_cq);
    ub->recv_jfc = urma_create_jfc(ub->context, &recv_cq);
    if (ub->send_jfc == NULL || ub->recv_jfc == NULL) {
        fprintf(stderr, "Create UB control completion queues failed (errno %d)\n", errno);
        return false;
    }
    urma_jfr_cfg_t receive = {
        .depth = BUFFER_SLOTS,
        .trans_mode = URMA_TM_RM,
        .max_sge = 1,
        .min_rnr_timer = URMA_TYPICAL_MIN_RNR_TIMER,
        .jfc = ub->recv_jfc,
        .token_value.token = 0xABCDEF
    };
    ub->jfr = urma_create_jfr(ub->context, &receive);
    if (ub->jfr == NULL) {
        fprintf(stderr, "Create UB control shared JFR failed (errno %d)\n", errno);
        return false;
    }
    urma_jetty_cfg_t jetty = {
        .id = local_jetty_id,
        .flag.bs.share_jfr = 1,
        .jfs_cfg = {
            .depth = 1,
            .flag.bs.multi_path = 1,
            .trans_mode = URMA_TM_RM,
            .priority = (uint8_t)priority,
            .max_sge = 1,
            .max_rsge = 1,
            .rnr_retry = URMA_TYPICAL_RNR_RETRY,
            .err_timeout = URMA_TYPICAL_ERR_TIMEOUT,
            .jfc = ub->send_jfc
        },
        .shared = {.jfr = ub->jfr, .jfc = ub->recv_jfc}
    };
    ub->jetty = urma_create_jetty(ub->context, &jetty);
    if (ub->jetty == NULL) {
        fprintf(stderr, "Create UB control Jetty failed (errno %d)\n", errno);
        return false;
    }
    if (local_jetty_id && ub->jetty->jetty_id.id != local_jetty_id) {
        fprintf(stderr, "Driver did not allocate the requested management Jetty ID\n");
        return false;
    }

    long page_size = sysconf(_SC_PAGESIZE);
    size_t alignment = page_size > MESSAGE_SIZE ? (size_t)page_size : MESSAGE_SIZE;
    size_t size = BUFFER_SLOTS * MESSAGE_SIZE;
    size = (size + alignment - 1) / alignment * alignment;
    memory->bytes = size;
    void *buffer = NULL;
    uint64_t start = now_ns();
    int alloc_status = posix_memalign(&buffer, alignment, size);
    record_memory_sample(memory, BUFFER_ALLOC, now_ns() - start, alloc_status == 0);
    if (alloc_status != 0) {
        fprintf(stderr, "Allocate UB control buffers failed\n");
        return false;
    }
    ub->buffer = buffer;
    start = now_ns();
    memset(ub->buffer, 0, size);
    record_memory_sample(memory, BUFFER_INIT, now_ns() - start, true);
    urma_seg_cfg_t segment = {
        .va = (uintptr_t)ub->buffer,
        .len = size,
        .flag.bs.access = URMA_ACCESS_LOCAL_ONLY,
        .token_value.token = 0xABCDEF
    };
    start = now_ns();
    ub->segment = urma_register_seg(ub->context, &segment);
    int register_errno = errno;
    record_memory_sample(memory, SEGMENT_REGISTER, now_ns() - start, ub->segment != NULL);
    if (ub->segment == NULL) {
        fprintf(stderr, "Register UB control buffers failed (errno %d)\n", register_errno);
        return false;
    }
    return true;
}

int control_ub_open(struct control *control, char *device, uint32_t eid_index, const char *local_eid,
                    const char *peer_eid, uint32_t jetty_id)
{
    control->ub = calloc(1, sizeof(*control->ub));
    struct control_ub *ub = control->ub;
    if (ub == NULL ||
        !create_resources(ub, &control->memory, device, eid_index, local_eid, control->server ? jetty_id : 0)) {
        return -1;
    }
    if (control->server && !post_receive(ub, HANDSHAKE_SLOT, 1)) {
        return -1;
    }
    for (unsigned int slot = FIRST_RECV_SLOT; slot < FIRST_RECV_SLOT + RECV_SLOTS; ++slot) {
        if (!post_receive(ub, slot, MESSAGE_SIZE)) {
            return -1;
        }
    }

    uint64_t deadline = now_ns() + control->timeout_ms * UINT64_C(1000000);
    unsigned char handshake = 'H', reply;
    if (control->server) {
        char selected_eid[INET6_ADDRSTRLEN];
        if (local_eid == NULL) {
            if (inet_ntop(AF_INET6, ub->context->eid.raw, selected_eid, sizeof(selected_eid)) == NULL) {
                perror("Format local management EID");
                return -1;
            }
            local_eid = selected_eid;
        }
        /* Publish readiness only after the fixed-ID Jetty and all receives exist. */
        printf("Listening on UB control %s jetty %u\n", local_eid, jetty_id);
        urma_cr_t completion;
        if (poll_completion(ub->recv_jfc, &completion, deadline) != 0) {
            return -1;
        }
        if (!completion.flag.bs.s_r || completion.user_ctx != HANDSHAKE_SLOT ||
            completion.completion_len != 1 || completion.remote_id.id == 0 ||
            ub->buffer[HANDSHAKE_SLOT * MESSAGE_SIZE] != handshake) {
            fprintf(stderr, "Invalid UB control handshake\n");
            return -1;
        }
        if (!import_peer(ub, &completion.remote_id) ||
            send_message(ub, &handshake, 1, deadline) != 0) {
            return -1;
        }
    } else {
        urma_jetty_id_t id = {.id = jetty_id};
        if (urma_str_to_eid(peer_eid, &id.eid) != 0) {
            fprintf(stderr, "Invalid server management EID %s\n", peer_eid);
            return -1;
        }
        printf("Connecting to UB control %s jetty %u\n", peer_eid, jetty_id);
        if (!import_peer(ub, &id) ||
            send_message(ub, &handshake, 1, deadline) != 0 ||
            receive_message(ub, &reply, 1, deadline) != 0) {
            return -1;
        }
        if (reply != handshake) {
            fprintf(stderr, "Invalid UB control handshake reply\n");
            return -1;
        }
    }
    control->usable = true;
    return 0;
}

int control_ub_exchange(struct control *control, const void *local, void *remote, size_t size)
{
    const unsigned char *out = local;
    unsigned char *in = remote;
    uint64_t deadline = now_ns() + control->timeout_ms * UINT64_C(1000000);
    while (size) {
        uint32_t chunk = size > MESSAGE_SIZE ? MESSAGE_SIZE : (uint32_t)size;
        if (control->server) {
            if (receive_message(control->ub, in, chunk, deadline) != 0 ||
                send_message(control->ub, out, chunk, deadline) != 0) {
                return -1;
            }
        } else if (send_message(control->ub, out, chunk, deadline) != 0 ||
                   receive_message(control->ub, in, chunk, deadline) != 0) {
            return -1;
        }
        out += chunk;
        in += chunk;
        size -= chunk;
    }
    return 0;
}

bool control_ub_close(struct control *control)
{
    struct control_ub *ub = control->ub;
    if (ub == NULL) {
        return true;
    }
    if (ub->peer != NULL) {
        if (!urma_ok(urma_unimport_jetty(ub->peer), "unimport peer Jetty")) {
            return false;
        }
        ub->peer = NULL;
    }
    if (ub->jetty != NULL) {
        if (!urma_ok(urma_delete_jetty(ub->jetty), "delete Jetty")) {
            return false;
        }
        ub->jetty = NULL;
    }
    if (ub->jfr != NULL) {
        if (!urma_ok(urma_delete_jfr(ub->jfr), "delete JFR")) {
            return false;
        }
        ub->jfr = NULL;
    }
    if (ub->segment != NULL) {
        uint64_t start = now_ns();
        urma_status_t status = urma_unregister_seg(ub->segment);
        int unregister_errno = errno;
        record_memory_sample(&control->memory, SEGMENT_UNREGISTER, now_ns() - start,
                             status == URMA_SUCCESS);
        errno = unregister_errno;
        if (!urma_ok(status, "unregister segment")) {
            return false;
        }
        ub->segment = NULL;
    }
    if (ub->buffer != NULL) {
        uint64_t start = now_ns();
        free(ub->buffer);
        record_memory_sample(&control->memory, BUFFER_FREE, now_ns() - start, true);
        ub->buffer = NULL;
    }
    if (ub->recv_jfc != NULL) {
        if (!urma_ok(urma_delete_jfc(ub->recv_jfc), "delete receive JFC")) {
            return false;
        }
        ub->recv_jfc = NULL;
    }
    if (ub->send_jfc != NULL) {
        if (!urma_ok(urma_delete_jfc(ub->send_jfc), "delete send JFC")) {
            return false;
        }
        ub->send_jfc = NULL;
    }
    if (ub->context != NULL) {
        if (!urma_ok(urma_delete_context(ub->context), "delete context")) {
            return false;
        }
        ub->context = NULL;
    }
    if (ub->initialized && !urma_ok(urma_uninit(), "urma_uninit")) {
        return false;
    }
    free(ub);
    control->ub = NULL;
    return true;
}
