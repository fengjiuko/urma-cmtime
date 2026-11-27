/* SPDX-License-Identifier: MIT */
#include "benchmark.h"
#include "control.h"
#include "endpoint.h"

#include <errno.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum step {
    CREATE_JETTY,
    IMPORT_JETTY,
    BIND_JETTY,
    UNBIND_JETTY,
    UNIMPORT_JETTY,
    DELETE_JETTY,
    STEP_COUNT
};

static const char *const step_name[] = {
    [CREATE_JETTY] = "create_jetty",
    [IMPORT_JETTY] = "import_jetty",
    [BIND_JETTY] = "bind_jetty",
    [UNBIND_JETTY] = "unbind_jetty",
    [UNIMPORT_JETTY] = "unimport_jetty",
    [DELETE_JETTY] = "delete_jetty"
};

struct connection {
    urma_jetty_t *jetty;
    urma_target_jetty_t *target;
    urma_rjetty_t descriptor;
    bool bound;
};

struct step_stats {
    uint32_t succeeded;
    uint32_t failed;
    uint64_t min;
    uint64_t max;
    uint64_t sum;
    uint64_t total;
};

typedef unsigned char wire_id[URMA_EID_SIZE + 2 * sizeof(uint32_t)];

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

static void record_success(struct step_stats *stats, uint64_t duration)
{
    if (stats->succeeded == 0 || duration < stats->min) {
        stats->min = duration;
    }
    if (duration > stats->max) {
        stats->max = duration;
    }

    ++stats->succeeded;
    stats->sum += duration;
}

static urma_status_t run_operation(struct endpoint *ep, struct connection *conn, enum step step)
{
    urma_status_t status;
    switch (step) {
    case CREATE_JETTY:
        conn->jetty = urma_create_jetty(ep->context, &ep->jetty_cfg);
        return conn->jetty != NULL ? URMA_SUCCESS : URMA_FAIL;
    case IMPORT_JETTY:
        conn->target = urma_import_jetty(ep->context, &conn->descriptor, &ep->token);
        return conn->target != NULL ? URMA_SUCCESS : URMA_FAIL;
    case BIND_JETTY:
        status = urma_bind_jetty(conn->jetty, conn->target);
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
    default:
        return true;
    }
}

static bool run_step(struct endpoint *ep, struct connection *connections, uint32_t count,
                     enum step step, struct step_stats *stats)
{
    uint64_t start = now_ns();
    for (uint32_t i = 0; i < count; ++i) {
        if (!operation_needed(&connections[i], step)) {
            continue;
        }

        errno = 0;
        uint64_t started = now_ns();
        urma_status_t status = run_operation(ep, &connections[i], step);
        int operation_errno = errno;
        uint64_t elapsed = now_ns() - started;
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
    return stats->failed == 0;
}

static void print_stats(const struct step_stats stats[STEP_COUNT], uint32_t count,
                        uint64_t exchange_ns, bool exchanged, uint64_t ready_ns, bool ready)
{
    printf("%-17s %9s %9s %9s %12s %12s %12s %12s %12s\n",
           "stage", "ok", "failed", "skipped", "min (us)", "avg (us)", "max (us)",
           "sum (us)", "total (us)");
    for (enum step step = CREATE_JETTY; step < STEP_COUNT; ++step) {
        const struct step_stats *s = &stats[step];
        printf("%-17s %9u %9u %9u", step_name[step], s->succeeded, s->failed,
               count - s->succeeded - s->failed);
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
                      uint64_t *exchange_ns, bool *exchanged)
{
    bool ok = run_step(ep, connections, count, CREATE_JETTY, &stats[CREATE_JETTY]);
    if (!control_phase(control, STAGE_CREATE, ok)) {
        return false;
    }
    uint64_t start = now_ns();
    *exchanged = exchange_ids(control, connections, count, local, remote);
    *exchange_ns = now_ns() - start;
    if (!*exchanged) {
        return false;
    }

    ok = run_step(ep, connections, count, IMPORT_JETTY, &stats[IMPORT_JETTY]);
    if (!control_phase(control, STAGE_IMPORT, ok)) {
        return false;
    }
    ok = run_step(ep, connections, count, BIND_JETTY, &stats[BIND_JETTY]);
    return control_phase(control, STAGE_BIND, ok);
}

bool run_round(struct control *control, struct endpoint *ep, uint32_t count, bool report, bool verify)
{
    struct connection *connections = calloc(count, sizeof(*connections));
    wire_id *local = calloc(count, sizeof(*local));
    wire_id *remote = calloc(count, sizeof(*remote));
    bool allocated = connections != NULL && local != NULL && remote != NULL;
    if (!allocated) {
        fprintf(stderr, "Allocate benchmark state for %u connections failed\n", count);
    }
    bool ok = control_phase(control, STAGE_ALLOCATE, allocated);
    if (ok) {
        struct step_stats stats[STEP_COUNT] = {0};
        uint64_t exchange_ns = 0;
        bool exchanged = false;
        uint64_t start = now_ns();
        bool ready = establish(control, ep, connections, count, local, remote,
                               stats, &exchange_ns, &exchanged);
        uint64_t ready_ns = now_ns() - start;
        ok = ready;

        if (ok && verify) {
            struct connection *conn = &connections[0];
            ok = endpoint_post_receive(ep, conn->jetty, control->server);
            ok = control_phase(control, STAGE_RECEIVE, ok);
            if (ok) {
                ok = endpoint_check_message(ep, conn->jetty, conn->target, control->server,
                                            control->timeout_ms);
                ok = control_phase(control, STAGE_VERIFY, ok);
            }
        }

        bool unbound = run_step(ep, connections, count, UNBIND_JETTY, &stats[UNBIND_JETTY]);
        bool unimported = run_step(ep, connections, count, UNIMPORT_JETTY, &stats[UNIMPORT_JETTY]);
        bool released = control_phase(control, STAGE_DISCONNECT, unbound && unimported);
        bool deleted = run_step(ep, connections, count, DELETE_JETTY, &stats[DELETE_JETTY]);
        ok = control_phase(control, STAGE_DELETE, deleted) && released && ok;

        if (report) {
            print_stats(stats, count, exchange_ns, exchanged, ready_ns, ready);
        }
    }

    free(remote);
    free(local);
    free(connections);
    return ok;
}
