/* SPDX-License-Identifier: MIT */
#include "benchmark.h"
#include "control.h"
#include "control_ub.h"
#include "endpoint.h"
#include "token_timing.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
/* Optional symbol from instrumentation/urma_cp_token.patch. */
extern void urma_cmtime_token_probe(uint64_t *sample) __attribute__((weak));

enum step {
    CREATE_JETTY,
    ALLOC_SEG_BUFFER,
    INIT_SEG_BUFFER,
    ALLOC_TOKEN_ID,
    REGISTER_SEG,
    IMPORT_SEG,
    GET_TP,
    IMPORT_JETTY,
    BIND_JETTY,
    UNBIND_JETTY,
    UNIMPORT_JETTY,
    UNIMPORT_SEG,
    UNREGISTER_SEG,
    FREE_TOKEN_ID,
    FREE_SEG_BUFFER,
    DELETE_JETTY,
    STEP_COUNT
};

static const char *const step_name[] = {
    [CREATE_JETTY] = "create_jetty",
    [ALLOC_SEG_BUFFER] = "alloc_seg_buffer",
    [INIT_SEG_BUFFER] = "init_seg_buffer",
    [ALLOC_TOKEN_ID] = "alloc_token_id",
    [REGISTER_SEG] = "register_seg",
    [IMPORT_SEG] = "import_seg",
    [GET_TP] = "get_tp",
    [IMPORT_JETTY] = "import_jetty",
    [BIND_JETTY] = "bind_jetty",
    [UNBIND_JETTY] = "unbind_jetty",
    [UNIMPORT_JETTY] = "unimport_jetty",
    [UNIMPORT_SEG] = "unimport_seg",
    [UNREGISTER_SEG] = "unregister_seg",
    [FREE_TOKEN_ID] = "free_token_id",
    [FREE_SEG_BUFFER] = "free_seg_buffer",
    [DELETE_JETTY] = "delete_jetty"
};

struct connection {
    urma_jetty_t *jetty;
    urma_target_jetty_t *target;
    urma_rjetty_t descriptor;
    bool bound;
    void *buffer;
    urma_target_seg_t *local_segment;
    urma_target_seg_t *remote_segment;
    urma_token_id_t *token_id;
    urma_seg_t segment_descriptor;
    urma_tp_info_t tp;
    urma_active_tp_cfg_t active;
};

struct step_stats {
    uint64_t *api_samples; /* Only for measured token allocations in a diagnostic run. */
    uint32_t succeeded;
    uint32_t failed;
    uint64_t min;
    uint64_t max;
    uint64_t sum;
    uint64_t total;
    uint64_t *samples;
};

enum batch_stage {
    EXCHANGE_SEGMENTS, EXCHANGE_TPS, SYNC_CREATE, SYNC_REGISTER_SEG,
    SYNC_IMPORT_SEG, SYNC_GET_TP, SYNC_IMPORT_JETTY, SYNC_BIND_JETTY, BATCH_STAGE_COUNT
};

static const char *const batch_name[] = {
    "exchange_segments", "exchange_tps", "sync_create", "sync_register_seg",
    "sync_import_seg", "sync_get_tp", "sync_import_jetty", "sync_bind_jetty"
};

struct batch_timing {
    /* Adjacent windows share timestamps on the local monotonic clock. */
    uint64_t created, segments_ready, ids_ready, bound;
    uint64_t duration[BATCH_STAGE_COUNT];
    bool attempted[BATCH_STAGE_COUNT];
};

static bool timed_phase(struct control *control, uint32_t phase, bool ok,
                         struct batch_timing *timing, enum batch_stage stage)
{
    uint64_t start = now_ns();
    bool result = control_phase(control, phase, ok);
    timing->duration[stage] = now_ns() - start;
    timing->attempted[stage] = true;
    return result;
}

typedef unsigned char wire_id[URMA_EID_SIZE + 2 * sizeof(uint32_t)];
typedef unsigned char wire_segment[URMA_EID_SIZE + 7 * sizeof(uint32_t)];
typedef uint32_t wire_tp[3];

static bool segment_step(enum step step)
{
    switch (step) {
    case ALLOC_SEG_BUFFER:
    case INIT_SEG_BUFFER:
    case ALLOC_TOKEN_ID:
    case REGISTER_SEG:
    case IMPORT_SEG:
    case UNIMPORT_SEG:
    case UNREGISTER_SEG:
    case FREE_TOKEN_ID:
    case FREE_SEG_BUFFER:
        return true;
    default:
        return false;
    }
}

static bool step_enabled(const struct endpoint *ep, enum step step)
{
    if (step == GET_TP) {
        return ep->tp_aware;
    }
    return !segment_step(step) || ep->segment_bytes != 0;
}

static uint32_t segment_count(const struct endpoint *ep, uint32_t count)
{
    return ep->seg_pre_jetty ? count : 1;
}

static void encode_id(wire_id wire, const urma_jetty_id_t *id)
{
    uint32_t fields[] = {htonl(id->uasid), htonl(id->id)};
    memcpy(wire, id->eid.raw, URMA_EID_SIZE);
    memcpy(wire + URMA_EID_SIZE, fields, sizeof(fields));
}

static void decode_id(const wire_id wire, urma_jetty_id_t *id)
{
    uint32_t fields[2];
    memcpy(id->eid.raw, wire, URMA_EID_SIZE);
    memcpy(fields, wire + URMA_EID_SIZE, sizeof(fields));
    id->uasid = ntohl(fields[0]);
    id->id = ntohl(fields[1]);
}

static bool exchange_descriptors(struct control *control, void *local, void *remote, size_t bytes,
                                 bool compact, bool ok)
{
    if (!compact) {
        return control_exchange(control, local, remote, bytes) == 0;
    }
    /* Even on failure both peers exchange the negotiated length. Never encode partial objects. */
    if (!ok) {
        memset(local, 0, bytes);
    }
    ((unsigned char *)local)[bytes] = ok;
    if (control_exchange(control, local, remote, bytes + 1) != 0) {
        return false;
    }
    if (((unsigned char *)remote)[bytes] != 1) {
        fprintf(stderr, "Peer failed to prepare descriptors\n");
        return false;
    }
    return ok;
}

static bool exchange_ids(struct control *control, struct connection *connections, uint32_t count,
                         wire_id *local, wire_id *remote)
{
    for (uint32_t i = 0; i < count; ++i) {
        encode_id(local[i], &connections[i].jetty->jetty_id);
    }
    if (control_exchange(control, local, remote, count * sizeof(*local)) != 0) {
        return false;
    }
    for (uint32_t i = 0; i < count; ++i) {
        urma_rjetty_t *descriptor = &connections[i].descriptor;
        decode_id(remote[i], &descriptor->jetty_id);
        descriptor->trans_mode = URMA_TM_RC;
        descriptor->type = URMA_JETTY;
        descriptor->tp_type = URMA_RTP;
    }
    return true;
}

static bool exchange_segments(struct control *control, struct connection *connections, uint32_t count,
                               void *local_buffer, void *remote_buffer, bool compact, bool ok)
{
    wire_segment *local = local_buffer, *remote = remote_buffer;
    for (uint32_t i = 0; ok && i < count; ++i) {
        const urma_seg_t *s = &connections[i].local_segment->seg;
        uint32_t fields[] = {htonl(s->ubva.uasid), htonl((uint32_t)(s->ubva.va >> 32)),
            htonl((uint32_t)s->ubva.va), htonl((uint32_t)(s->len >> 32)), htonl((uint32_t)s->len),
            htonl(s->attr.value), htonl(s->token_id)};
        memcpy(local[i], s->ubva.eid.raw, URMA_EID_SIZE);
        memcpy(local[i] + URMA_EID_SIZE, fields, sizeof(fields));
    }
    if (!exchange_descriptors(control, local, remote, count * sizeof(*local), compact, ok)) {
        return false;
    }
    for (uint32_t i = 0; i < count; ++i) {
        urma_seg_t *s = &connections[i].segment_descriptor;
        uint32_t fields[7];
        memcpy(s->ubva.eid.raw, remote[i], URMA_EID_SIZE);
        memcpy(fields, remote[i] + URMA_EID_SIZE, sizeof(fields));
        s->ubva.uasid = ntohl(fields[0]);
        s->ubva.va = ((uint64_t)ntohl(fields[1]) << 32) | ntohl(fields[2]);
        s->len = ((uint64_t)ntohl(fields[3]) << 32) | ntohl(fields[4]);
        s->attr.value = ntohl(fields[5]);
        s->token_id = ntohl(fields[6]);
    }
    return true;
}

static bool exchange_tps(struct control *control, struct connection *connections, uint32_t count,
                         void *local_buffer, void *remote_buffer, bool compact, bool ok)
{
    wire_tp *local = local_buffer, *remote = remote_buffer;
    for (uint32_t i = 0; ok && i < count; ++i) {
        uint64_t handle = connections[i].tp.tp_handle;
        connections[i].active.tp_handle = handle;
        connections[i].active.tp_attr.tx_psn = (uint32_t)random();
        local[i][0] = htonl((uint32_t)(handle >> 32));
        local[i][1] = htonl((uint32_t)handle);
        local[i][2] = htonl(connections[i].active.tp_attr.tx_psn);
    }
    if (!exchange_descriptors(control, local, remote, count * sizeof(*local), compact, ok)) {
        return false;
    }
    for (uint32_t i = 0; i < count; ++i) {
        connections[i].active.peer_tp_handle =
            ((uint64_t)ntohl(remote[i][0]) << 32) | ntohl(remote[i][1]);
        connections[i].active.tp_attr.rx_psn = ntohl(remote[i][2]);
    }
    return true;
}

static void record_success(struct step_stats *stats, uint64_t duration)
{
    if (stats->succeeded == 0 || duration < stats->min) {
        stats->min = duration;
    }
    if (duration > stats->max) {
        stats->max = duration;
    }

    if (stats->samples != NULL) {
        stats->samples[stats->succeeded] = duration;
    }
    ++stats->succeeded;
    stats->sum += duration;
}

static int compare_duration(const void *left, const void *right)
{
    uint64_t a = *(const uint64_t *)left;
    uint64_t b = *(const uint64_t *)right;
    return (a > b) - (a < b);
}

static void print_samples(const char *phase, uint64_t *samples, uint32_t count)
{
    enum { SAMPLES_PER_LINE = 128 };
    if (count == 0) {
        return;
    }
    for (uint32_t i = 0; i < count; ++i) {
        if (i % SAMPLES_PER_LINE == 0) {
            printf("stage_samples_ns %s", phase);
        }
        printf(" %" PRIu64, samples[i]);
        if ((i + 1) % SAMPLES_PER_LINE == 0 || i + 1 == count) {
            putchar('\n');
        }
    }
    qsort(samples, count, sizeof(*samples), compare_duration);
    uint32_t p50_index = (count + 1) / 2 - 1;
    uint32_t p99_index = count - count / 100 - 1;
    printf("stage_percentiles %s samples=%u p50_us=%.3f p99_us=%.3f\n",
           phase, count, samples[p50_index] / 1000.0, samples[p99_index] / 1000.0);
}

static urma_status_t run_operation(struct endpoint *ep, struct connection *conn, enum step step,
                                   size_t segment_size)
{
    urma_status_t status;
    switch (step) {
    case CREATE_JETTY:
        conn->jetty = urma_create_jetty(ep->context, &ep->jetty_cfg);
        return conn->jetty != NULL ? URMA_SUCCESS : URMA_FAIL;
    case ALLOC_SEG_BUFFER: {
        long page_size = sysconf(_SC_PAGESIZE);
        if (page_size <= 0) {
            return URMA_FAIL;
        }
        int rc = posix_memalign(&conn->buffer, (size_t)page_size, segment_size);
        errno = rc;
        return rc == 0 ? URMA_SUCCESS : URMA_FAIL;
    }
    case INIT_SEG_BUFFER:
        memset(conn->buffer, 0, segment_size);
        return URMA_SUCCESS;
    case ALLOC_TOKEN_ID:
#ifdef HAVE_URMA_ALLOC_TOKEN_ID_EX
        if (ep->token_id_entry) {
            urma_token_id_flag_t flag = {.bs.multi_seg = 0};
            conn->token_id = urma_alloc_token_id_ex(ep->context, flag);
        } else
#endif
        {
            conn->token_id = urma_alloc_token_id(ep->context);
        }
        return conn->token_id != NULL ? URMA_SUCCESS : URMA_FAIL;
    case REGISTER_SEG: {
        urma_seg_cfg_t cfg = {.va = (uintptr_t)conn->buffer, .len = segment_size,
            .flag.bs.access = URMA_ACCESS_READ | URMA_ACCESS_WRITE,
            .flag.bs.token_policy = URMA_TOKEN_NONE, .flag.bs.token_id_valid = URMA_TOKEN_ID_VALID,
            .flag.bs.cacheable = URMA_NON_CACHEABLE, .token_id = conn->token_id,
            .token_value = ep->token};
        conn->local_segment = urma_register_seg(ep->context, &cfg);
        return conn->local_segment != NULL ? URMA_SUCCESS : URMA_FAIL;
    }
    case IMPORT_SEG: {
        urma_import_seg_flag_t flag = {.bs.access = URMA_ACCESS_READ | URMA_ACCESS_WRITE,
                                      .bs.mapping = URMA_SEG_NOMAP};
        conn->remote_segment = urma_import_seg(ep->context, &conn->segment_descriptor, &ep->token, 0, flag);
        return conn->remote_segment != NULL ? URMA_SUCCESS : URMA_FAIL;
    }
    case GET_TP: {
        urma_get_tp_cfg_t cfg = {.flag.bs.rtp = 1, .trans_mode = URMA_TM_RC,
            .local_eid = conn->jetty->jetty_id.eid, .peer_eid = conn->descriptor.jetty_id.eid};
        uint32_t count = 1;
        status = urma_get_tp_list(ep->context, &cfg, &count, &conn->tp);
        return status == URMA_SUCCESS && count == 1 ? URMA_SUCCESS : URMA_FAIL;
    }
    case IMPORT_JETTY:
        conn->target = ep->tp_aware ?
            urma_import_jetty_ex(ep->context, &conn->descriptor, &ep->token, &conn->active) :
            urma_import_jetty(ep->context, &conn->descriptor, &ep->token);
        return conn->target != NULL ? URMA_SUCCESS : URMA_FAIL;
    case BIND_JETTY:
        status = ep->tp_aware ? urma_bind_jetty_ex(conn->jetty, conn->target, &conn->active) :
                               urma_bind_jetty(conn->jetty, conn->target);
        conn->bound = status == URMA_SUCCESS;
        return status;
    case UNBIND_JETTY:
        status = urma_unbind_jetty(conn->jetty);
        if (status == URMA_SUCCESS) {
            conn->bound = false;
        }
        return status;
    case UNIMPORT_JETTY:
        status = urma_unimport_jetty(conn->target);
        if (status == URMA_SUCCESS) {
            conn->target = NULL;
        }
        return status;
    case DELETE_JETTY:
        status = urma_delete_jetty(conn->jetty);
        if (status == URMA_SUCCESS) {
            conn->jetty = NULL;
        }
        return status;
    case UNIMPORT_SEG:
        status = urma_unimport_seg(conn->remote_segment);
        if (status == URMA_SUCCESS) {
            conn->remote_segment = NULL;
        }
        return status;
    case UNREGISTER_SEG:
        status = urma_unregister_seg(conn->local_segment);
        if (status == URMA_SUCCESS) {
            conn->local_segment = NULL;
        }
        return status;
    case FREE_SEG_BUFFER:
        free(conn->buffer);
        conn->buffer = NULL;
        return URMA_SUCCESS;
    case FREE_TOKEN_ID:
        status = urma_free_token_id(conn->token_id);
        if (status == URMA_SUCCESS) {
            conn->token_id = NULL;
        }
        return status;
    case STEP_COUNT:
        break;
    }
    return URMA_EINVAL;
}

static bool operation_needed(const struct connection *conn, enum step step)
{
    switch (step) {
    case UNBIND_JETTY:
        return conn->bound;
    case UNIMPORT_JETTY:
        return conn->target != NULL && !conn->bound;
    case DELETE_JETTY:
        return conn->jetty != NULL && !conn->bound;
    case UNIMPORT_SEG:
        return conn->remote_segment != NULL;
    case UNREGISTER_SEG:
        return conn->local_segment != NULL;
    case FREE_SEG_BUFFER:
        return conn->buffer != NULL && conn->local_segment == NULL;
    case FREE_TOKEN_ID:
        return conn->token_id != NULL && conn->local_segment == NULL;
    default:
        return true;
    }
}

static void print_live_step(enum step step, const struct step_stats *stats, uint32_t count)
{
    uint32_t attempted = stats->succeeded + stats->failed;

    if (attempted == 0) {
        return;
    }

    printf("live %s ok=%u failed=%u skipped=%u", step_name[step],
           stats->succeeded, stats->failed, count - attempted);
    if (stats->succeeded > 0) {
        printf(" min_us=%.3f avg_us=%.3f max_us=%.3f sum_us=%.3f",
               stats->min / 1000.0, stats->sum / (1000.0 * stats->succeeded),
               stats->max / 1000.0, stats->sum / 1000.0);
    } else {
        printf(" min_us=- avg_us=- max_us=- sum_us=-");
    }
    printf(" total_us=%.3f\n", stats->total / 1000.0);
}

static bool run_step(struct endpoint *ep, struct connection *connections, uint32_t count,
                     enum step step, struct step_stats *stats, bool live_metrics)
{
    if (!step_enabled(ep, step)) {
        return true;
    }
    size_t segment_size = ep->segment_bytes;
    if (segment_step(step)) {
        /* A shared segment covers the whole batch and only connection 0 owns it. */
        segment_size *= ep->seg_pre_jetty ? 1 : count;
        count = segment_count(ep, count);
    }
    uint64_t start = now_ns();
    for (uint32_t i = 0; i < count; ++i) {
        if (!operation_needed(&connections[i], step)) {
            continue;
        }

        if (stats->api_samples != NULL) {
            stats->api_samples[i] = UINT64_MAX;
            urma_cmtime_token_probe(&stats->api_samples[i]);
        }
        errno = 0;
        uint64_t started = now_ns();
        urma_status_t status = run_operation(ep, &connections[i], step, segment_size);
        int operation_errno = errno;
        uint64_t elapsed = now_ns() - started;
        if (stats->api_samples != NULL) {
            urma_cmtime_token_probe(NULL);
            if (status == URMA_SUCCESS && stats->api_samples[i] > elapsed) {
                fprintf(stderr, "Missing or invalid liburma token timing at sample %u\n", i + 1);
                ++stats->failed;
                break;
            }
        }
        if (status == URMA_SUCCESS) {
            record_success(stats, elapsed);
            continue;
        }

        if (stats->failed++ == 0) {
            fprintf(stderr, "%s failed at connection %u (URMA status %d, errno %d)\n",
                    step_name[step], i + 1, (int)status, operation_errno);
        }
        if (step <= BIND_JETTY) {
            break;
        }
    }
    stats->total = now_ns() - start;
    if (live_metrics) {
        print_live_step(step, stats, count);
    }
    return stats->failed == 0;
}

static void print_stats(const struct endpoint *ep, const struct step_stats stats[STEP_COUNT], uint32_t count,
                        uint64_t exchange_ns, bool exchanged, uint64_t ready_ns, bool ready)
{
    printf("%-17s %9s %9s %9s %12s %12s %12s %12s %12s\n",
           "stage", "ok", "failed", "skipped", "min (us)", "avg (us)", "max (us)",
           "sum (us)", "total (us)");
    for (enum step step = CREATE_JETTY; step < STEP_COUNT; ++step) {
        if (!step_enabled(ep, step)) {
            continue;
        }
        const struct step_stats *s = &stats[step];
        uint32_t expected = segment_step(step) ? segment_count(ep, count) : count;
        printf("%-17s %9u %9u %9u", step_name[step], s->succeeded, s->failed,
               expected - s->succeeded - s->failed);
        if (s->succeeded > 0) {
            printf(" %12.3f %12.3f %12.3f %12.3f",
                   s->min / 1000.0, s->sum / (1000.0 * s->succeeded), s->max / 1000.0,
                   s->sum / 1000.0);
        } else {
            printf(" %12s %12s %12s %12s", "-", "-", "-", "-");
        }
        if (s->succeeded + s->failed > 0) {
            printf(" %12.3f\n", s->total / 1000.0);
        } else {
            printf(" %12s\n", "-");
        }
    }

    if (exchanged) {
        printf("exchange_ids_us  %.3f\n", exchange_ns / 1000.0);
    }
    if (ready) {
        printf("batch_ready_us   %.3f\n", ready_ns / 1000.0);
        if (ready_ns > 0) {
            printf("connections/s    %.3f\n", count * 1e9 / ready_ns);
        }
    }
}

static bool establish(struct control *control, struct endpoint *ep, struct connection *connections,
                      uint32_t count, wire_id *local, wire_id *remote, struct step_stats stats[],
                      uint64_t *exchange_ns, bool *exchanged, bool live_metrics, struct batch_timing *timing)
{
    bool ok = run_step(ep, connections, count, CREATE_JETTY, &stats[CREATE_JETTY], live_metrics);
    if (!timed_phase(control, STAGE_CREATE, ok, timing, SYNC_CREATE)) {
        return false;
    }
    timing->created = now_ns();
    if (ep->segment_bytes != 0) {
        ok = run_step(ep, connections, count, ALLOC_SEG_BUFFER, &stats[ALLOC_SEG_BUFFER], live_metrics) &&
             run_step(ep, connections, count, INIT_SEG_BUFFER, &stats[INIT_SEG_BUFFER], live_metrics) &&
             run_step(ep, connections, count, ALLOC_TOKEN_ID, &stats[ALLOC_TOKEN_ID], live_metrics) &&
             run_step(ep, connections, count, REGISTER_SEG, &stats[REGISTER_SEG], live_metrics);
        if (!ep->compact_sync && !timed_phase(control, STAGE_REGISTER_SEG, ok, timing, SYNC_REGISTER_SEG)) {
            return false;
        }
        uint64_t start = now_ns();
        ok = exchange_segments(control, connections, segment_count(ep, count), local, remote, ep->compact_sync, ok);
        timing->duration[EXCHANGE_SEGMENTS] = now_ns() - start;
        timing->attempted[EXCHANGE_SEGMENTS] = true;
        if (!ok) {
            return false;
        }
        ok = run_step(ep, connections, count, IMPORT_SEG, &stats[IMPORT_SEG], live_metrics);
        if (!timed_phase(control, STAGE_IMPORT_SEG, ok, timing, SYNC_IMPORT_SEG)) {
            return false;
        }
    }
    timing->segments_ready = ep->segment_bytes ? now_ns() : timing->created;
    *exchanged = exchange_ids(control, connections, count, local, remote);
    timing->ids_ready = now_ns();
    *exchange_ns = timing->ids_ready - timing->segments_ready;
    if (!*exchanged) {
        return false;
    }
    if (live_metrics) {
        printf("live exchange_ids connections=%u total_us=%.3f\n", count, *exchange_ns / 1000.0);
    }

    if (ep->tp_aware) {
        ok = run_step(ep, connections, count, GET_TP, &stats[GET_TP], live_metrics);
        if (!ep->compact_sync && !timed_phase(control, STAGE_GET_TP, ok, timing, SYNC_GET_TP)) {
            return false;
        }
        uint64_t start = now_ns();
        ok = exchange_tps(control, connections, count, local, remote, ep->compact_sync, ok);
        timing->duration[EXCHANGE_TPS] = now_ns() - start;
        timing->attempted[EXCHANGE_TPS] = true;
        if (!ok) {
            return false;
        }
    }
    ok = run_step(ep, connections, count, IMPORT_JETTY, &stats[IMPORT_JETTY], live_metrics);
    if (!timed_phase(control, STAGE_IMPORT, ok, timing, SYNC_IMPORT_JETTY)) {
        return false;
    }
    ok = run_step(ep, connections, count, BIND_JETTY, &stats[BIND_JETTY], live_metrics);
    timing->bound = now_ns();
    return control_phase(control, STAGE_BIND, ok);
}

static void verification_tag(unsigned char tag[4], uint32_t index, bool server)
{
    tag[0] = (unsigned char)(1 + index % 127 + (server ? 128 : 0));
    tag[1] = (unsigned char)(index >> 16);
    tag[2] = (unsigned char)(index >> 8);
    tag[3] = (unsigned char)index;
}

static bool verify_batch(struct control *control, struct endpoint *ep, struct connection *connections,
                         uint32_t count)
{
    bool ok = token_timing_phase("verify") && endpoint_prepare_verify(ep, control->server);
    unsigned char tag[4];
    uint32_t length = ep->segment_bytes < sizeof(tag) ? ep->segment_bytes : sizeof(tag);
    if (ok && length) {
        for (uint32_t i = 0; i < count; ++i) {
            struct connection *owner = &connections[ep->seg_pre_jetty ? i : 0];
            size_t offset = ep->seg_pre_jetty ? 0 : (size_t)i * ep->segment_bytes;
            verification_tag(tag, i, control->server);
            memcpy((unsigned char *)owner->buffer + offset, tag, length);
        }
    }
    if (!control_phase(control, STAGE_RECEIVE, ok)) {
        return false;
    }
    for (uint32_t i = 0; i < count; ++i) {
        struct connection *conn = &connections[i];
        if (length) {
            struct connection *owner = &connections[ep->seg_pre_jetty ? i : 0];
            size_t offset = ep->seg_pre_jetty ? 0 : (size_t)i * ep->segment_bytes;
            verification_tag(tag, i, !control->server);
            ok = endpoint_check_read(ep, conn->jetty, conn->target, owner->remote_segment,
                                     owner->segment_descriptor.ubva.va + offset, tag, length,
                                     control->timeout_ms);
        } else {
            ok = endpoint_post_receive(ep, conn->jetty);
            if (!control_phase(control, STAGE_RECEIVE, ok)) {
                return false;
            }
            ok = endpoint_check_message(ep, conn->jetty, conn->target, control->server,
                                        control->timeout_ms);
        }
        if (!ok) {
            fprintf(stderr, "Verification failed at connection %u\n", i + 1);
        }
        if (!control_phase(control, STAGE_VERIFY, ok)) {
            return false;
        }
    }
    return true;
}

static void print_windows(const struct batch_timing *t, const struct step_stats *stats,
                          uint64_t start, uint64_t end)
{
    uint64_t jetty = 0, segment = 0;
    for (enum step step = CREATE_JETTY; step <= BIND_JETTY; ++step) {
        if (segment_step(step)) {
            segment += stats[step].sum;
        } else {
            jetty += stats[step].sum;
        }
    }
    printf("stage_batch_ns create_path %" PRIu64 "\n", t->created - start);
    printf("stage_batch_ns segment_path %" PRIu64 "\n", t->segments_ready - t->created);
    printf("stage_batch_ns tp_path %" PRIu64 "\n", end - t->ids_ready);
    printf("stage_batch_ns tp_pre_confirm %" PRIu64 "\n", t->bound - t->ids_ready);
    printf("stage_batch_ns jetty_local %" PRIu64 "\n", jetty);
    printf("stage_batch_ns segment_local %" PRIu64 "\n", segment);
    printf("stage_batch_ns setup_local %" PRIu64 "\n", jetty + segment);
}

bool run_round(struct control *control, struct endpoint *ep, uint32_t count, enum round_mode mode, bool verify)
{
    if (!token_timing_phase(mode == ROUND_WARMUP ? "warmup" : "measure")) {
        return false;
    }
    bool live_metrics = mode == ROUND_MEASURE_LIVE;
    bool measured = mode == ROUND_MEASURE || live_metrics;
    const char *probe = getenv("URMA_API_TIMING");
    bool trace_api = measured && probe != NULL && strcmp(probe, "1") == 0;
    bool trace_valid = !trace_api || (ep->segment_bytes && urma_cmtime_token_probe != NULL);
    if (!trace_valid) {
        fprintf(stderr, "URMA_API_TIMING=1 requires segments and liburma built with urma_cp_token.patch\n");
    }
    struct connection *connections = calloc(count, sizeof(*connections));
    /* Reuse scratch storage for ID, segment and TP exchanges. */
    wire_id *local = calloc(1, (size_t)count * sizeof(wire_segment) + 1);
    wire_id *remote = calloc(1, (size_t)count * sizeof(wire_segment) + 1);
    /* One series per phase, plus the sum of enabled setup calls per connection. */
    uint64_t *samples = measured ? calloc((size_t)(STEP_COUNT + 1 + trace_api) * count, sizeof(*samples)) : NULL;
    bool segment_fits = ep->seg_pre_jetty || ep->segment_bytes == 0 ||
                        count <= SIZE_MAX / ep->segment_bytes;
    bool allocated = segment_fits && connections != NULL && local != NULL && remote != NULL &&
                     (!measured || samples != NULL) && trace_valid;
    if (!allocated) {
        fprintf(stderr, "Allocate benchmark state for %u connections failed\n", count);
    }
    bool ok = control_phase(control, STAGE_ALLOCATE, allocated);
    if (ok) {
        struct step_stats stats[STEP_COUNT] = {0};
        if (measured) {
            for (enum step step = CREATE_JETTY; step < STEP_COUNT; ++step) {
                stats[step].samples = samples + (size_t)step * count;
            }
            if (trace_api) {
                stats[ALLOC_TOKEN_ID].api_samples = samples + (size_t)(STEP_COUNT + 1) * count;
            }
        }
        uint64_t exchange_ns = 0;
        bool exchanged = false;
        struct batch_timing timing = {0};
        uint64_t start = now_ns();
        bool ready = establish(control, ep, connections, count, local, remote,
                               stats, &exchange_ns, &exchanged, live_metrics, &timing);
        uint64_t end = now_ns();
        uint64_t ready_ns = end - start;
        if (timing.bound) {
            timing.duration[SYNC_BIND_JETTY] = end - timing.bound;
            timing.attempted[SYNC_BIND_JETTY] = true;
        }
        ok = ready;
        if (live_metrics && ready) {
            printf("live batch_ready connections=%u total_us=%.3f", count, ready_ns / 1000.0);
            if (ready_ns > 0) {
                printf(" connections_per_s=%.3f", count * 1e9 / ready_ns);
            }
            printf("\n");
        }

        if (ok && verify) {
            ok = verify_batch(control, ep, connections, count);
        }

        bool unbound = run_step(ep, connections, count, UNBIND_JETTY, &stats[UNBIND_JETTY], live_metrics);
        bool unimported = run_step(ep, connections, count, UNIMPORT_JETTY, &stats[UNIMPORT_JETTY], live_metrics);
        bool released = control_phase(control, STAGE_DISCONNECT, unbound && unimported);
        bool deleted = run_step(ep, connections, count, DELETE_JETTY, &stats[DELETE_JETTY], live_metrics);
        if (ep->segment_bytes != 0) {
            bool segments = run_step(ep, connections, count, UNIMPORT_SEG, &stats[UNIMPORT_SEG], live_metrics);
            /* Keep local registrations alive until both peers release their imports. */
            segments = control_phase(control, STAGE_UNIMPORT_SEG, segments);
            if (segments) {
                segments = run_step(ep, connections, count, UNREGISTER_SEG, &stats[UNREGISTER_SEG], live_metrics);
                segments = run_step(ep, connections, count, FREE_TOKEN_ID, &stats[FREE_TOKEN_ID], live_metrics) &&
                           segments;
                segments = run_step(ep, connections, count, FREE_SEG_BUFFER, &stats[FREE_SEG_BUFFER], live_metrics) &&
                           segments;
            }
            released = released && segments;
        }
        ok = control_phase(control, STAGE_DELETE, deleted) && released && ok;

        if (measured) {
            printf("control_exchange_plan exchange_ids_bytes=%zu exchange_segments_bytes=%zu"
                   " exchange_tps_bytes=%zu ub_chunk_bytes=%u request_reply_window=1\n",
                   (size_t)count * sizeof(wire_id),
                   ep->segment_bytes ? (size_t)segment_count(ep, count) * sizeof(wire_segment) + ep->compact_sync : 0,
                   ep->tp_aware ? (size_t)count * sizeof(wire_tp) + ep->compact_sync : 0,
                   control->protocol == CONTROL_UB ? CONTROL_UB_CHUNK_BYTES : 0);
            printf("timing_begin version=2 stack=urma mode=%s role=%s group=rc_rtp connections=%u"
                   " tp_aware=%u segment_bytes=%u shared_receive=1 threads=1"
                   " seg_pre_jetty=%u token_id_mode=%s verify=%u live_metrics=%u compact_sync=%u cold_start=%u\n",
                   control->protocol == CONTROL_UB ? "ub" : "tcp",
                   control->server ? "server" : "client", count, ep->tp_aware, ep->segment_bytes,
                   ep->seg_pre_jetty, token_id_mode(ep->segment_bytes, ep->token_id_entry), verify, live_metrics,
                   ep->compact_sync, ep->cold_start_ns != 0);
            if (ok && verify) {
                printf("verification_passed method=%s connections=%u\n",
                       ep->segment_bytes ? "read" : "send_recv", count);
            }
            print_stats(ep, stats, count, exchange_ns, exchanged, ready_ns, ready);
            if (exchanged) {
                printf("stage_batch_ns exchange_ids %" PRIu64 "\n", exchange_ns);
            }
            if (ready) {
                print_windows(&timing, stats, start, end);
                if (ep->cold_start_ns) {
                    printf("stage_batch_ns startup_to_ready %" PRIu64 "\n", end - ep->cold_start_ns);
                }
                printf("stage_batch_ns batch_ready %" PRIu64 "\n", ready_ns);
            }
            for (enum batch_stage stage = EXCHANGE_SEGMENTS; stage < BATCH_STAGE_COUNT; ++stage) {
                if (timing.attempted[stage]) {
                    printf("stage_batch_ns %s %" PRIu64 "\n", batch_name[stage], timing.duration[stage]);
                }
            }
            if (ep->tp_aware) {
                for (uint32_t i = 0; i < count; ++i) {
                    printf("tp_binding connection=%u local_handle=%" PRIu64 " peer_handle=%" PRIu64
                           " tx_psn=%u rx_psn=%u\n", i + 1, connections[i].active.tp_handle,
                           connections[i].active.peer_tp_handle, connections[i].active.tp_attr.tx_psn,
                           connections[i].active.tp_attr.rx_psn);
                }
            }
            if (ready) {
                uint64_t *setup = samples + (size_t)STEP_COUNT * count;
                for (uint32_t i = 0; i < count; ++i) {
                    for (enum step step = CREATE_JETTY; step <= BIND_JETTY; ++step) {
                        if (step_enabled(ep, step) && (!segment_step(step) || ep->seg_pre_jetty)) {
                            setup[i] += stats[step].samples[i];
                        }
                    }
                }
                print_samples("local_setup", setup, count);
            }
            if (trace_api) {
                print_samples("alloc_token_id_api", stats[ALLOC_TOKEN_ID].api_samples,
                              stats[ALLOC_TOKEN_ID].succeeded);
            }
            for (enum step step = CREATE_JETTY; step < STEP_COUNT; ++step) {
                print_samples(step_name[step], stats[step].samples, stats[step].succeeded);
            }
            printf("timing_end status=%s\n", ok ? "ok" : "failed");
        }
    }

    free(samples);
    free(remote);
    free(local);
    free(connections);
    return ok;
}
