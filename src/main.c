/* SPDX-License-Identifier: MIT */
#include "benchmark.h"
#include "control.h"
#include "control_ub.h"
#include "endpoint.h"
#include "token_timing.h"

#include <errno.h>
#include <getopt.h>
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct config {
    const char *client_host;
    const char *bind_host;
    char *device;
    const char *port;
    const char *mgmt_addr;
    enum control_protocol protocol;
    uint32_t jetty_id;
    uint32_t eid_index;
    uint32_t count;
    uint32_t timeout_ms;
    bool server;
    bool verify;
    bool live_metrics;
    bool compact_sync;
    bool cold_start;
    bool tp_aware;
    bool seg_pre_jetty;
    bool token_id_entry;
    uint32_t segment_bytes;
};

static void usage(FILE *stream)
{
    fprintf(stream,
        "Usage: urma_cmtime (--server | --client HOST) --device DEV [options]\n"
        "  -s, --server           Listen for a management connection\n"
        "  -C, --client HOST      Connect to the server's control address\n"
        "  -d, --device DEV       Local UDMA device, for example udma0\n"
        "  -e, --eid-index N      Local EID index (default 0)\n"
        "  -b, --bind HOST        Server control listen address (default 0.0.0.0)\n"
        "  -p, --port PORT        TCP control port (default 18515)\n"
        "      --mgmt-proto NAME  Management channel tcp (default) or ub\n"
        "      --mgmt-addr EID    Override local UB management EID (default DEV/EID index)\n"
        "  -P, --jetty-id ID      Server management Jetty ID, required for ub\n"
        "  -c, --connections N    Jetty pairs in the measured batch (default 100)\n"
        "  -t, --timeout-ms MS    Timeout for management setup, exchanges and\n"
        "                        verification polling (default 30000)\n"
        "  -v, --verify           Verify measured Jettys after timing (READ with segments)\n"
        "  -l, --live-metrics     Print results as measured stages finish\n"
        "      --compact-sync     Piggyback registration and TP status on descriptors\n"
        "      --cold-start       Skip warmup and time management open through ready\n"
        "      --tp-aware         Exchange TP handles and use explicit import/bind\n"
        "      --segment-bytes N  Bytes per Jetty in a shared segment (default 0: disabled)\n"
        "      --seg_pre_jetty    Register/import a separate segment per Jetty\n"
        "      --token-id-mode M  table (default) or entry (requires SDK alloc_token_id_ex)\n"
        "  -h, --help             Show this help\n");
}

static bool parse_number(const char *arg, uint32_t min, uint32_t max, uint32_t *value)
{
    if (*arg < '0' || *arg > '9') {
        return false;
    }
    char *end;
    errno = 0;
    unsigned long parsed = strtoul(arg, &end, 10);
    if (errno != 0 || *end != '\0' || parsed < min || parsed > max) {
        return false;
    }
    *value = (uint32_t)parsed;
    return true;
}

static bool parse_args(int argc, char **argv, struct config *cfg)
{
    enum { OPT_MGMT_PROTO = 256, OPT_MGMT_ADDR, OPT_TP_AWARE, OPT_SEGMENT_BYTES,
           OPT_SEG_PRE_JETTY, OPT_TOKEN_ID_MODE, OPT_COMPACT, OPT_COLD };
    static const struct option options[] = {
        {"server", no_argument, NULL, 's'},
        {"client", required_argument, NULL, 'C'},
        {"device", required_argument, NULL, 'd'},
        {"eid-index", required_argument, NULL, 'e'},
        {"bind", required_argument, NULL, 'b'},
        {"port", required_argument, NULL, 'p'},
        {"mgmt-proto", required_argument, NULL, OPT_MGMT_PROTO},
        {"mgmt_proto", required_argument, NULL, OPT_MGMT_PROTO},
        {"mgmt-addr", required_argument, NULL, OPT_MGMT_ADDR},
        {"mgmt_addr", required_argument, NULL, OPT_MGMT_ADDR},
        {"jetty-id", required_argument, NULL, 'P'},
        {"connections", required_argument, NULL, 'c'},
        {"timeout-ms", required_argument, NULL, 't'},
        {"verify", no_argument, NULL, 'v'},
        {"live-metrics", no_argument, NULL, 'l'},
        {"compact-sync", no_argument, NULL, OPT_COMPACT},
        {"cold-start", no_argument, NULL, OPT_COLD},
        {"tp-aware", no_argument, NULL, OPT_TP_AWARE},
        {"tp_aware", no_argument, NULL, OPT_TP_AWARE},
        {"segment-bytes", required_argument, NULL, OPT_SEGMENT_BYTES},
        {"seg_pre_jetty", no_argument, NULL, OPT_SEG_PRE_JETTY},
        {"seg-pre-jetty", no_argument, NULL, OPT_SEG_PRE_JETTY},
        {"token-id-mode", required_argument, NULL, OPT_TOKEN_ID_MODE},
        {"help", no_argument, NULL, 'h'},
        {NULL, 0, NULL, 0}
    };

    int option;
    bool port_set = false;
    while ((option = getopt_long(argc, argv, "sC:d:e:b:p:P:c:t:vlh", options, NULL)) != -1) {
        uint32_t port;
        switch (option) {
        case 's': cfg->server = true; break;
        case 'C': cfg->client_host = optarg; break;
        case 'd': cfg->device = optarg; break;
        case 'b': cfg->bind_host = optarg; break;
        case 'v': cfg->verify = true; break;
        case 'l': cfg->live_metrics = true; break;
        case OPT_COMPACT: cfg->compact_sync = true; break;
        case OPT_COLD: cfg->cold_start = true; break;
        case OPT_TP_AWARE: cfg->tp_aware = true; break;
        case OPT_SEG_PRE_JETTY: cfg->seg_pre_jetty = true; break;
        case OPT_TOKEN_ID_MODE:
            if (strcmp(optarg, "entry") == 0) {
#ifndef HAVE_URMA_ALLOC_TOKEN_ID_EX
                fprintf(stderr, "Entry token mode needs an SDK with urma_alloc_token_id_ex\n");
                return false;
#else
                cfg->token_id_entry = true;
#endif
            } else if (strcmp(optarg, "table") == 0) {
                cfg->token_id_entry = false;
            } else {
                return false;
            }
            break;
        case OPT_SEGMENT_BYTES:
            if (!parse_number(optarg, 0, UINT32_MAX, &cfg->segment_bytes)) {
                return false;
            }
            break;
        case OPT_MGMT_PROTO:
            if (strcmp(optarg, "tcp") == 0) {
                cfg->protocol = CONTROL_TCP;
            } else if (strcmp(optarg, "ub") == 0) {
                cfg->protocol = CONTROL_UB;
            } else {
                return false;
            }
            break;
        case OPT_MGMT_ADDR: cfg->mgmt_addr = optarg; break;
        case 'P':
            if (!parse_number(optarg, 1, UINT32_MAX, &cfg->jetty_id)) {
                return false;
            }
            break;
        case 'p':
            if (!parse_number(optarg, 1, 65535, &port)) {
                return false;
            }
            cfg->port = optarg;
            port_set = true;
            break;
        case 'e':
            if (!parse_number(optarg, 0, UINT32_MAX, &cfg->eid_index)) {
                return false;
            }
            break;
        case 'c':
            if (!parse_number(optarg, 1, 1000000, &cfg->count)) {
                return false;
            }
            break;
        case 't':
            if (!parse_number(optarg, 1, 3600000, &cfg->timeout_ms)) {
                return false;
            }
            break;
        case 'h':
            usage(stdout);
            exit(EXIT_SUCCESS);
        default:
            return false;
        }
    }

    if (cfg->protocol == CONTROL_UB) {
        if ((cfg->mgmt_addr != NULL && cfg->mgmt_addr[0] == '\0') ||
            cfg->jetty_id == 0 || cfg->bind_host != NULL || port_set) {
            return false;
        }
    } else if (cfg->mgmt_addr != NULL || cfg->jetty_id != 0) {
        return false;
    }
    if (!cfg->segment_bytes && (cfg->seg_pre_jetty || cfg->token_id_entry)) {
        fprintf(stderr, "Segment layout and entry token mode require --segment-bytes > 0\n");
        return false;
    }
    return optind == argc && cfg->device != NULL && cfg->device[0] != '\0' &&
           cfg->server != (cfg->client_host != NULL) &&
           (cfg->client_host == NULL || cfg->client_host[0] != '\0') &&
           (cfg->bind_host == NULL || (cfg->server && cfg->bind_host[0] != '\0'));
}

static bool hello(struct control *control, const struct config *cfg)
{
    /* Check version before exchanging the extended settings. */
    /* In-place verification changes the phase sequence. Reject an old peer before setup. */
    uint32_t version = (cfg->segment_bytes ? 3 : 2) + (cfg->verify ? 2 : 0);
    uint32_t flags = cfg->verify | (cfg->compact_sync << 1) | (cfg->cold_start << 2) |
                     (cfg->live_metrics << 3);
    uint32_t local[] = {htonl(0x55434d54), htonl(version), htonl(cfg->count), htonl(flags)};
    uint32_t remote[4];
    if (control_exchange(control, local, remote, sizeof(local)) != 0) {
        return false;
    }
    if (memcmp(local, remote, sizeof(local)) != 0) {
        fprintf(stderr, "Peer must use the same protocol version, connection count and verification, sync, warmup and live settings\n");
        return false;
    }
    uint32_t settings[] = {htonl(cfg->tp_aware), htonl(cfg->segment_bytes)}, peer[2];
    if (control_exchange(control, settings, peer, sizeof(settings)) != 0) {
        return false;
    }
    if (memcmp(settings, peer, sizeof(settings)) != 0) {
        fprintf(stderr, "Peer must use the same --tp-aware and --segment-bytes settings\n");
        return false;
    }
    if (cfg->segment_bytes) {
        uint32_t layout[] = {htonl(cfg->seg_pre_jetty), htonl(cfg->token_id_entry)}, peer_layout[2];
        if (control_exchange(control, layout, peer_layout, sizeof(layout)) != 0) {
            return false;
        }
        if (memcmp(layout, peer_layout, sizeof(layout)) != 0) {
            fprintf(stderr, "Peer must use the same segment layout and token ID mode\n");
            return false;
        }
    }
    printf("benchmark_config tp_aware=%u segment_bytes=%u seg_pre_jetty=%u token_id_mode=%s\n",
           cfg->tp_aware, cfg->segment_bytes, cfg->seg_pre_jetty,
           token_id_mode(cfg->segment_bytes, cfg->token_id_entry));
    if (cfg->segment_bytes) {
        uint32_t segments = cfg->seg_pre_jetty ? cfg->count : 1;
        uint64_t bytes = (uint64_t)cfg->segment_bytes * (cfg->seg_pre_jetty ? 1 : cfg->count);
        printf("segment_plan segments=%u bytes_per_segment=%" PRIu64
               " token_allocations=%u token_api=%s\n",
               segments, bytes, segments,
               cfg->token_id_entry ? "urma_alloc_token_id_ex(multi_seg=0)" : "urma_alloc_token_id");
    }
    return true;
}

static void print_memory_samples(const char *scope, const struct memory_timing *timing)
{
    static const char *const names[] = {
        [BUFFER_ALLOC] = "buffer_alloc",
        [BUFFER_INIT] = "buffer_init",
        [SEGMENT_REGISTER] = "segment_register",
        [SEGMENT_UNREGISTER] = "segment_unregister",
        [BUFFER_FREE] = "buffer_free"
    };
    for (enum memory_stage stage = BUFFER_ALLOC; stage < MEMORY_STAGE_COUNT; ++stage) {
        const struct memory_sample *sample = &timing->stages[stage];
        if (sample->attempted) {
            printf("memory_sample_ns %s %s %zu %s %" PRIu64 "\n", scope, names[stage],
                   timing->bytes, sample->ok ? "ok" : "failed", sample->duration_ns);
        }
    }
}

int main(int argc, char **argv)
{
    struct config cfg = {.port = "18515", .count = 100, .timeout_ms = 30000};
    if (!parse_args(argc, argv, &cfg)) {
        usage(stderr);
        return EXIT_FAILURE;
    }

    setvbuf(stdout, NULL, _IOLBF, 0);
    if (!token_timing_phase("startup")) {
        return EXIT_FAILURE;
    }
    printf("traffic_config management=%s business=urma_rc_rtp workload=connection_setup data_traffic=%s\n",
           cfg.protocol == CONTROL_UB ? "ub" : "tcp", cfg.verify ? "post_timing_verify" : "none");
    if (token_timing_enabled()) {
        printf("token_timing_context version=1 pid=%ld role=%s mgmt_proto=%s connections=%u"
               " segment_bytes=%u seg_pre_jetty=%u token_id_mode=%s tp_aware=%u\n",
               (long)getpid(), cfg.server ? "server" : "client",
               cfg.protocol == CONTROL_UB ? "ub" : "tcp", cfg.count, cfg.segment_bytes,
               cfg.seg_pre_jetty, token_id_mode(cfg.segment_bytes, cfg.token_id_entry), cfg.tp_aware);
    }
    struct control control = {
        .fd = -1, .server = cfg.server, .timeout_ms = cfg.timeout_ms, .protocol = cfg.protocol
    };
    const char *host = cfg.server ? cfg.bind_host : cfg.client_host;
    if (cfg.server && host == NULL) {
        host = "0.0.0.0";
    }
    int opened;
    uint64_t cold_start_ns = cfg.cold_start ? now_ns() : 0;
    if (cfg.protocol == CONTROL_UB) {
        opened = control_ub_open(&control, cfg.device, cfg.eid_index, cfg.mgmt_addr,
                                 cfg.client_host, cfg.jetty_id);
    } else {
        printf("%s TCP control %s port %s\n", cfg.server ? "Listening on" : "Connecting to", host, cfg.port);
        opened = control_open(&control, host, cfg.port);
    }
    if (opened != 0 || !hello(&control, &cfg)) {
        control_close(&control);
        print_memory_samples("ub_control", &control.memory);
        return EXIT_FAILURE;
    }

    struct endpoint ep = {.compact_sync = cfg.compact_sync, .cold_start_ns = cold_start_ns,
                          .tp_aware = cfg.tp_aware, .segment_bytes = cfg.segment_bytes,
                          .seg_pre_jetty = cfg.seg_pre_jetty, .token_id_entry = cfg.token_id_entry};
    uint64_t started = now_ns();
    bool ok = endpoint_open(&ep, cfg.device, cfg.eid_index, cfg.count);
    if (ok) {
        printf("endpoint_setup_us %.3f\n", (now_ns() - started) / 1000.0);
    }
    ok = control_phase(&control, STAGE_ENDPOINT, ok);
    if (ok) {
        printf("resource_config values=requested transport=rc tp_type=rtp send_depth=1 receive_depth=1 cq_depth=2 max_sge=1 inline_bytes=0 rnr_retry=%u err_timeout=%u warmup_connections=%u verify_after_timing=%u\n",
               ep.jetty_cfg.jfs_cfg.rnr_retry, ep.jetty_cfg.jfs_cfg.err_timeout, !cfg.cold_start, cfg.verify);
    }
    if (ok && !cfg.cold_start) {
        printf("Warming up one connection\n");
        ok = run_round(&control, &ep, 1, ROUND_WARMUP, false);
    }
    if (ok) {
        printf("Measuring %u connections\n", cfg.count);
        enum round_mode mode = cfg.live_metrics ? ROUND_MEASURE_LIVE : ROUND_MEASURE;
        ok = run_round(&control, &ep, cfg.count, mode, cfg.verify);
    }

    bool phase_ok = token_timing_phase("shutdown");
    bool closed = endpoint_close(&ep);
    ok = phase_ok && ok;
    ok = control_phase(&control, STAGE_SHUTDOWN, ok && closed);
    ok = control_close(&control) && ok;
    print_memory_samples("verify", &ep.memory);
    print_memory_samples("ub_control", &control.memory);
    return ok ? EXIT_SUCCESS : EXIT_FAILURE;
}
