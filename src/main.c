/* SPDX-License-Identifier: MIT */
#include "benchmark.h"
#include "control.h"
#include "endpoint.h"

#include <errno.h>
#include <getopt.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

struct config {
    const char *client_host;
    const char *bind_host;
    char *device;
    const char *port;
    uint32_t eid_index;
    uint32_t count;
    uint32_t timeout_ms;
    bool server;
    bool verify;
};

static void usage(FILE *stream)
{
    fprintf(stream,
        "Usage: urma_cmtime (--server | --client HOST) --device DEV [options]\n"
        "  -s, --server           Listen for the TCP control connection\n"
        "  -C, --client HOST      Connect to the server's control address\n"
        "  -d, --device DEV       Local UDMA device, for example udma0\n"
        "  -e, --eid-index N      Local EID index (default 0)\n"
        "  -b, --bind HOST        Server control listen address (default 0.0.0.0)\n"
        "  -p, --port PORT        TCP control port (default 18515)\n"
        "  -c, --connections N    Jetty pairs in the measured batch (default 100)\n"
        "  -t, --timeout-ms MS    Timeout for accept, connect, TCP exchanges and\n"
        "                        verification polling (default 30000)\n"
        "  -v, --verify           Run one extra SEND/RECV check after timing\n"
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
    static const struct option options[] = {
        {"server", no_argument, NULL, 's'},
        {"client", required_argument, NULL, 'C'},
        {"device", required_argument, NULL, 'd'},
        {"eid-index", required_argument, NULL, 'e'},
        {"bind", required_argument, NULL, 'b'},
        {"port", required_argument, NULL, 'p'},
        {"connections", required_argument, NULL, 'c'},
        {"timeout-ms", required_argument, NULL, 't'},
        {"verify", no_argument, NULL, 'v'},
        {"help", no_argument, NULL, 'h'},
        {NULL, 0, NULL, 0}
    };

    int option;
    while ((option = getopt_long(argc, argv, "sC:d:e:b:p:c:t:vh", options, NULL)) != -1) {
        uint32_t port;
        switch (option) {
        case 's': cfg->server = true; break;
        case 'C': cfg->client_host = optarg; break;
        case 'd': cfg->device = optarg; break;
        case 'b': cfg->bind_host = optarg; break;
        case 'v': cfg->verify = true; break;
        case 'p':
            if (!parse_number(optarg, 1, 65535, &port)) {
                return false;
            }
            cfg->port = optarg;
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

    return optind == argc && cfg->device != NULL && cfg->device[0] != '\0' &&
           cfg->server != (cfg->client_host != NULL) &&
           (cfg->client_host == NULL || cfg->client_host[0] != '\0') &&
           (cfg->bind_host == NULL || (cfg->server && cfg->bind_host[0] != '\0'));
}

static bool hello(struct control *control, const struct config *cfg)
{
    /* Fixed wire version for RC + RTP and the no-token verification policy. */
    uint32_t local[] = {htonl(0x55434d54), htonl(1), htonl(cfg->count), htonl(cfg->verify)};
    uint32_t remote[4];
    if (control_exchange(control, local, remote, sizeof(local)) != 0) {
        return false;
    }
    if (memcmp(local, remote, sizeof(local)) != 0) {
        fprintf(stderr, "Peer must use the same protocol version, connection count and --verify setting\n");
        return false;
    }
    return true;
}

int main(int argc, char **argv)
{
    struct config cfg = {.port = "18515", .count = 100, .timeout_ms = 30000};
    if (!parse_args(argc, argv, &cfg)) {
        usage(stderr);
        return EXIT_FAILURE;
    }

    setvbuf(stdout, NULL, _IOLBF, 0);
    struct control control = {.fd = -1, .server = cfg.server, .timeout_ms = cfg.timeout_ms};
    const char *host = cfg.server ? cfg.bind_host : cfg.client_host;
    if (cfg.server && host == NULL) {
        host = "0.0.0.0";
    }
    printf("%s TCP control %s port %s\n", cfg.server ? "Listening on" : "Connecting to", host, cfg.port);
    if (control_open(&control, host, cfg.port) != 0) {
        return EXIT_FAILURE;
    }
    if (!hello(&control, &cfg)) {
        close(control.fd);
        return EXIT_FAILURE;
    }

    struct endpoint ep = {0};
    uint64_t started = now_ns();
    bool ok = endpoint_open(&ep, cfg.device, cfg.eid_index, cfg.count);
    if (ok) {
        printf("endpoint_setup_us %.3f\n", (now_ns() - started) / 1000.0);
    }
    ok = control_phase(&control, STAGE_ENDPOINT, ok);
    if (ok) {
        printf("Warming up one connection\n");
        ok = run_round(&control, &ep, 1, false, false);
    }
    if (ok) {
        printf("Measuring %u connections\n", cfg.count);
        ok = run_round(&control, &ep, cfg.count, true, false);
    }
    if (ok && cfg.verify) {
        ok = run_round(&control, &ep, 1, false, true);
        if (ok) {
            printf("URMA SEND/RECV verification passed\n");
        }
    }

    bool closed = endpoint_close(&ep);
    ok = control_phase(&control, STAGE_SHUTDOWN, ok && closed);
    close(control.fd);
    return ok ? EXIT_SUCCESS : EXIT_FAILURE;
}
