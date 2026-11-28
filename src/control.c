/* SPDX-License-Identifier: MIT */
#include "control.h"
#include "control_ub.h"

#include <arpa/inet.h>
#include <errno.h>
#include <netdb.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#define NS_PER_MS UINT64_C(1000000)

uint64_t now_ns(void)
{
    struct timespec time;
    clock_gettime(CLOCK_MONOTONIC, &time);
    return (uint64_t)time.tv_sec * UINT64_C(1000000000) + (uint64_t)time.tv_nsec;
}

static int wait_for(int fd, short events, uint64_t deadline)
{
    struct pollfd poll_fd = {.fd = fd, .events = events};

    for (;;) {
        uint64_t now = now_ns();
        if (now >= deadline) {
            errno = ETIMEDOUT;
            return -1;
        }
        int ms = (int)((deadline - now + NS_PER_MS - 1) / NS_PER_MS);
        int result = poll(&poll_fd, 1, ms);
        if (result > 0) {
            return 0;
        }
        if (result == 0) {
            errno = ETIMEDOUT;
            return -1;
        }
        if (errno != EINTR) {
            return -1;
        }
    }
}

static int connect_to(int fd, const struct addrinfo *address, uint64_t deadline)
{
    if (connect(fd, address->ai_addr, address->ai_addrlen) == 0) {
        return 0;
    }
    if (errno != EINPROGRESS || wait_for(fd, POLLOUT, deadline) != 0) {
        return -1;
    }

    int error;
    socklen_t length = sizeof(error);
    if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &error, &length) != 0) {
        return -1;
    }
    if (error != 0) {
        errno = error;
        return -1;
    }
    return 0;
}

static int accept_from(int fd, const struct addrinfo *address, uint64_t deadline)
{
    const int enabled = 1;
    if (setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &enabled, sizeof(enabled)) != 0 ||
        bind(fd, address->ai_addr, address->ai_addrlen) != 0 ||
        listen(fd, 1) != 0) {
        return -1;
    }

    while (wait_for(fd, POLLIN, deadline) == 0) {
        int peer = accept4(fd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (peer >= 0 || (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK)) {
            return peer;
        }
    }
    return -1;
}

int control_open(struct control *control, const char *host, const char *port)
{
    struct addrinfo hints = {
        .ai_family = AF_UNSPEC,
        .ai_socktype = SOCK_STREAM,
        .ai_flags = AI_NUMERICSERV | (control->server ? AI_PASSIVE : 0)
    };
    struct addrinfo *addresses;
    int result = getaddrinfo(host, port, &hints, &addresses);
    if (result != 0) {
        fprintf(stderr, "Resolve control address: %s\n", gai_strerror(result));
        return -1;
    }

    uint64_t deadline = now_ns() + control->timeout_ms * NS_PER_MS;
    int error = EADDRNOTAVAIL;
    for (const struct addrinfo *addr = addresses; addr != NULL; addr = addr->ai_next) {
        int fd = socket(addr->ai_family, addr->ai_socktype | SOCK_NONBLOCK | SOCK_CLOEXEC,
                        addr->ai_protocol);
        if (fd < 0) {
            error = errno;
            continue;
        }
        if (control->server) {
            control->fd = accept_from(fd, addr, deadline);
        } else if (connect_to(fd, addr, deadline) == 0) {
            control->fd = fd;
            break;
        }
        error = errno;
        close(fd);
        if (control->fd >= 0 || error == ETIMEDOUT) {
            break;
        }
    }
    freeaddrinfo(addresses);

    if (control->fd < 0) {
        fprintf(stderr, "Open TCP control connection: %s\n", strerror(error));
        return -1;
    }
    const int enabled = 1;
    if (setsockopt(control->fd, IPPROTO_TCP, TCP_NODELAY, &enabled, sizeof(enabled)) != 0) {
        perror("Set TCP_NODELAY");
        close(control->fd);
        control->fd = -1;
        return -1;
    }

    control->usable = true;
    return 0;
}

static int transfer(int fd, const void *out, void *in, size_t size, uint64_t deadline)
{
    const unsigned char *tx = out;
    unsigned char *rx = in;
    size_t done = 0;

    while (done < size) {
        if (wait_for(fd, tx != NULL ? POLLOUT : POLLIN, deadline) != 0) {
            return -1;
        }

        ssize_t result = tx != NULL ? send(fd, tx + done, size - done, MSG_NOSIGNAL)
                                    : recv(fd, rx + done, size - done, 0);
        if (result > 0) {
            done += (size_t)result;
        } else if (result == 0) {
            errno = ECONNRESET;
            return -1;
        } else if (errno != EINTR && errno != EAGAIN && errno != EWOULDBLOCK) {
            return -1;
        }
    }
    return 0;
}

int control_exchange(struct control *control, const void *local, void *remote, size_t size)
{
    if (!control->usable) {
        return -1;
    }
    if (control->protocol == CONTROL_UB) {
        int result = control_ub_exchange(control, local, remote, size);
        if (result != 0) {
            control->usable = false;
        }
        return result;
    }

    const uint64_t deadline = now_ns() + control->timeout_ms * NS_PER_MS;
    int fd = control->fd;
    int result;
    /* Opposite I/O order allows endpoint arrays larger than the TCP buffers. */
    if (control->server) {
        result = transfer(fd, NULL, remote, size, deadline);
        if (result == 0) {
            result = transfer(fd, local, NULL, size, deadline);
        }
    } else {
        result = transfer(fd, local, NULL, size, deadline);
        if (result == 0) {
            result = transfer(fd, NULL, remote, size, deadline);
        }
    }

    if (result != 0) {
        perror("Exchange TCP control data");
        control->usable = false;
        shutdown(fd, SHUT_RDWR);
    }
    return result;
}

bool control_phase(struct control *control, uint32_t phase, bool ok)
{
    uint32_t local[] = {htonl(phase), htonl(ok ? 1 : 0)};
    uint32_t remote[2];

    if (control_exchange(control, local, remote, sizeof(local)) != 0) {
        return false;
    }
    if (remote[0] != local[0] || ntohl(remote[1]) > 1) {
        fprintf(stderr, "Unexpected peer status at stage %u\n", phase);
        control->usable = false;
        if (control->fd >= 0) {
            shutdown(control->fd, SHUT_RDWR);
        }
        return false;
    }
    if (remote[1] == 0) {
        fprintf(stderr, "Peer reported failure at stage %u\n", phase);
        return false;
    }
    return ok;
}

bool control_close(struct control *control)
{
    control->usable = false;
    if (control->protocol == CONTROL_UB) {
        return control_ub_close(control);
    }
    if (control->fd >= 0) {
        int result = close(control->fd);
        control->fd = -1;
        return result == 0;
    }
    return true;
}
