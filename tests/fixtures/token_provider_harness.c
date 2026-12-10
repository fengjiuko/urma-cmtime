/* SPDX-License-Identifier: MIT */
#define _GNU_SOURCE
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static __thread uint64_t wall_ns=1000000000, cpu_ns=1000000;
static unsigned int clock_calls, allocated, released, ummu_frees;
static const char *scenario;
static unsigned int count;
static int table;
static int test_clock(clockid_t id, struct timespec *time)
{
    __atomic_fetch_add(&clock_calls,1,__ATOMIC_RELAXED);
    assert(id==CLOCK_MONOTONIC || id==CLOCK_THREAD_CPUTIME_ID);
    if (!strcmp(scenario,"clock-failure") && id==CLOCK_THREAD_CPUTIME_ID) {
        errno=EINVAL;
        return -1;
    }
    uint64_t value=id==CLOCK_MONOTONIC ? wall_ns : cpu_ns;
    time->tv_sec=value/1000000000;
    time->tv_nsec=value%1000000000;
    return 0;
}
static void *test_calloc(size_t count, size_t size);
static void test_free(void *memory);
#define clock_gettime test_clock
#define calloc test_calloc
#define free test_free
#include "udma_u_tid.c"
#undef clock_gettime
#undef calloc
#undef free

static void *test_calloc(size_t number, size_t size)
{
    wall_ns+=300; cpu_ns+=300;
    if (!strcmp(scenario,"calloc-failure")) { errno=ENOMEM; return NULL; }
    __atomic_fetch_add(&allocated,1,__ATOMIC_RELAXED);
    return calloc(number,size);
}
static void test_free(void *memory)
{
    __atomic_fetch_add(&released,1,__ATOMIC_RELAXED);
    free(memory);
}
int ummu_allocate_tid(struct ummu_tid_attr *attr,uint32_t *tid)
{
    assert(attr->mode==(table ? MAPT_MODE_TABLE : MAPT_MODE_ENTRY));
    wall_ns+=!strcmp(scenario,"cmd-slow") ? 6000 : 8400000;
    cpu_ns+=!strcmp(scenario,"cmd-slow") ? 4000 : 70000;
    if (!strcmp(scenario,"ummu-failure")) { errno=EIO; return -7; }
    *tid=!strcmp(scenario,"overflow") ? UDMA_MAX_TID+1 : 123;
    return 0;
}
int ummu_free_tid(uint32_t tid)
{
    (void)tid;
    __atomic_fetch_add(&ummu_frees,1,__ATOMIC_RELAXED);
    wall_ns+=1000; cpu_ns+=100;
    if (!strcmp(scenario,"cmd-failure")) errno=EBUSY;
    return 0;
}
int urma_cmd_alloc_token_id(urma_context_t *context,urma_token_id_t *token,urma_cmd_udrv_priv_t *data)
{
    assert(context && token && *(const uint32_t *)data->in==(123<<UDMA_TID_SHIFT));
    wall_ns+=!strcmp(scenario,"cmd-slow") ? 8400000 : 6000;
    cpu_ns+=!strcmp(scenario,"cmd-slow") ? 70000 : 4000;
    if (!strcmp(scenario,"cmd-failure")) { errno=EACCES; return -9; }
    return 0;
}
int urma_cmd_free_token_id(urma_token_id_t *token) { assert(token); return 0; }
static void *worker(void *arg)
{
    (void)arg;
    urma_context_t context={0};
    for (unsigned int i=0;i<count;i++) {
        errno=77;
        urma_token_id_flag_t flag={.bs.multi_seg=table};
        urma_token_id_t *token=table ? udma_u_alloc_tid(&context) : udma_u_alloc_tid_ex(&context,flag);
        if (!strcmp(scenario,"calloc-failure")) { assert(!token && errno==ENOMEM); }
        else if (!strcmp(scenario,"ummu-failure")) { assert(!token && errno==EIO); }
        else if (!strcmp(scenario,"cmd-failure")) { assert(!token && errno==EBUSY); }
        else if (!strcmp(scenario,"overflow")) { assert(!token && errno==77); }
        else { assert(token && errno==77); assert(udma_u_free_tid(token)==URMA_SUCCESS); }
    }
    return NULL;
}
int main(int argc,char **argv)
{
    assert(argc==5);
    scenario=argv[1]; table=atoi(argv[2]); count=atoi(argv[3]); unsigned int threads=atoi(argv[4]);
    assert(threads>0 && threads<=8);
    printf("token_timing_context version=1 pid=%ld role=client mgmt_proto=tcp connections=%u segment_bytes=4096 seg_pre_jetty=1 token_id_mode=%s tp_aware=1\n",
           (long)getpid(),count*threads,table ? "table" : "entry");
    pthread_t workers[8];
    for (unsigned int i=0;i<threads;i++) assert(pthread_create(&workers[i],NULL,worker,NULL)==0);
    for (unsigned int i=0;i<threads;i++) assert(pthread_join(workers[i],NULL)==0);
    assert(allocated==released);
    if (!strcmp(scenario,"ummu-failure") || !strcmp(scenario,"calloc-failure")) assert(ummu_frees==0);
    if (getenv("UDMA_TOKEN_TIMING") && !strcmp(getenv("UDMA_TOKEN_TIMING"),"0")) assert(clock_calls==0);
    fprintf(stderr,"HARNESS_BEFORE_EXIT\n");
    return 0;
}
