/* SPDX-License-Identifier: MIT */
/* Software double for TCP loopback tests. No hardware or system-wide installation. */
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include "endpoint.h"

static urma_cr_t completions[2];
static unsigned int pending;
static urma_sge_t receive;
static void *buffers[32];
static unsigned int registered;
static unsigned int created;

bool __wrap_endpoint_open(struct endpoint *ep, char *name, uint32_t index, uint32_t count)
{
    puts("receive_queue shared");
    return count <= 16;
}

urma_jetty_t *urma_create_jetty(urma_context_t *ctx, urma_jetty_cfg_t *cfg)
{
    urma_jetty_t *j = calloc(1, sizeof(*j));
    j->jetty_id.id = ++created;
    return j;
}

urma_target_jetty_t *urma_import_jetty(urma_context_t *ctx, urma_rjetty_t *r, urma_token_t *token)
{
    urma_target_jetty_t *target = calloc(1, sizeof(*target));
    target->id = r->jetty_id;
    return target;
}

urma_target_jetty_t *urma_import_jetty_ex(urma_context_t *ctx, urma_rjetty_t *r, urma_token_t *token,
                                          urma_import_jetty_ex_cfg_t *cfg)
{
    assert(cfg->tp_handle && cfg->peer_tp_handle);
    return urma_import_jetty(ctx, r, token);
}

urma_status_t urma_get_tp_list(urma_context_t *ctx, urma_get_tp_cfg_t *cfg, uint32_t *n, urma_tp_info_t *tp)
{
    assert(*n == 1);
    if (getenv("TEST_GET_TP_FAIL")) {
        return URMA_FAIL;
    }
    usleep(1000);
    tp->tp_handle = 42;
    return URMA_SUCCESS;
}

urma_status_t urma_bind_jetty(urma_jetty_t *jetty, urma_target_jetty_t *target)
{
    assert(jetty->jetty_id.id == target->id.id);
    return URMA_SUCCESS;
}

urma_status_t urma_bind_jetty_ex(urma_jetty_t *j, urma_target_jetty_t *t, urma_bind_jetty_ex_cfg_t *cfg)
{
    return created > 1 && getenv("TEST_EEXIST") ? URMA_EEXIST : urma_bind_jetty(j, t);
}

urma_token_id_t *urma_alloc_token_id(urma_context_t *ctx)
{
    usleep(2000);
    return calloc(1, sizeof(urma_token_id_t));
}

urma_target_seg_t *urma_register_seg(urma_context_t *ctx, urma_seg_cfg_t *cfg)
{
    if (getenv("TEST_REGISTER_FAIL")) {
        return NULL;
    }
    urma_target_seg_t *s = calloc(1, sizeof(*s));
    s->seg.ubva.va = cfg->va;
    s->seg.len = cfg->len;
    s->seg.token_id = registered;
    buffers[registered++] = (void *)cfg->va;
    return s;
}

urma_target_seg_t *urma_import_seg(urma_context_t *ctx, urma_seg_t *seg, urma_token_t *token,
                                   uint64_t addr, urma_import_seg_flag_t flag)
{
    urma_target_seg_t *s = calloc(1, sizeof(*s));
    s->seg = *seg;
    return s;
}

urma_status_t urma_post_jetty_recv_wr(urma_jetty_t *j, urma_jfr_wr_t *wr, urma_jfr_wr_t **bad)
{
    receive = *wr->src.sge;
    completions[pending++] = (urma_cr_t){.flag.bs.s_r = 1, .user_ctx = wr->user_ctx,
        .completion_len = receive.len, .status = URMA_CR_SUCCESS};
    return URMA_SUCCESS;
}

urma_status_t urma_post_jetty_send_wr(urma_jetty_t *j, urma_jfs_wr_t *wr, urma_jfs_wr_t **bad)
{
    assert(j->jetty_id.id == wr->tjetty->id.id);
    if (wr->opcode == URMA_OPC_READ) {
        /* Mirror the peer's allocation order. Only the role bit differs. */
        urma_sge_t *src = wr->rw.src.sge;
        urma_seg_t *seg = &src->tseg->seg;
        size_t offset = src->addr - seg->ubva.va;
        assert(offset + src->len <= seg->len && seg->token_id < registered);
        unsigned char *dst = (void *)wr->rw.dst.sge->addr;
        memcpy(dst, (unsigned char *)buffers[seg->token_id] + offset, src->len);
        if (!getenv("TEST_CORRUPT")) {
            dst[0] ^= 128;
        }
    } else {
        assert(wr->opcode == URMA_OPC_SEND && pending == 1);
        const char *message = (void *)wr->send.src.sge->addr;
        memcpy((void *)receive.addr, *message == 's' ? "client\0" : "server\0", 8);
    }
    completions[pending++] = (urma_cr_t){.user_ctx = wr->user_ctx, .status = URMA_CR_SUCCESS};
    return URMA_SUCCESS;
}

int urma_poll_jfc(urma_jfc_t *jfc, int count, urma_cr_t *cr)
{
    assert(pending && count == 1);
    *cr = completions[--pending];
    return 1;
}

urma_status_t urma_unbind_jetty(urma_jetty_t *j) { return URMA_SUCCESS; }
urma_status_t urma_unimport_jetty(urma_target_jetty_t *t) { free(t); return URMA_SUCCESS; }
urma_status_t urma_delete_jetty(urma_jetty_t *j) { free(j); return URMA_SUCCESS; }
urma_status_t urma_unimport_seg(urma_target_seg_t *s) { free(s); return URMA_SUCCESS; }
urma_status_t urma_unregister_seg(urma_target_seg_t *s) { free(s); return URMA_SUCCESS; }
urma_status_t urma_free_token_id(urma_token_id_t *t) { free(t); return URMA_SUCCESS; }
