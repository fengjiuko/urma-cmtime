/* Test declarations for the external UMMU ABI used by udma_u_tid.c. */
#ifndef TEST_UMMU_API_H
#define TEST_UMMU_API_H
#include <stdint.h>
enum ummu_mapt_mode { MAPT_MODE_ENTRY, MAPT_MODE_TABLE };
struct ummu_tid_attr { enum ummu_mapt_mode mode; };
int ummu_allocate_tid(struct ummu_tid_attr *attr, uint32_t *tid);
int ummu_free_tid(uint32_t tid);
#endif
