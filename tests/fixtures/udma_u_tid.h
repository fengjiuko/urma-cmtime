/* Minimal provider dependency declarations; production code is patched unchanged. */
#ifndef TEST_UDMA_U_TID_H
#define TEST_UDMA_U_TID_H
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
typedef struct { int value; } urma_context_t;
typedef struct { urma_context_t *urma_ctx; uint32_t token_id; } urma_token_id_t;
typedef struct { struct { unsigned int multi_seg; } bs; } urma_token_id_flag_t;
typedef struct { const void *in; } urma_cmd_udrv_priv_t;
typedef int urma_status_t;
struct udma_u_tid { urma_token_id_t base; uint32_t tid; };
#define UDMA_MAX_TID 65535
#define UDMA_TID_SHIFT 8
#define URMA_FAIL (-1)
#define URMA_SUCCESS 0
#define UDMA_LOG_ERR(...) ((void)0)
static inline struct udma_u_tid *to_udma_u_tid(urma_token_id_t *token) { return (struct udma_u_tid *)token; }
static inline void udma_u_set_udata(urma_cmd_udrv_priv_t *data, const void *in, size_t in_size,
                                  void *out, size_t out_size)
{ (void)in_size; (void)out; (void)out_size; data->in=in; }
int urma_cmd_alloc_token_id(urma_context_t *context, urma_token_id_t *token, urma_cmd_udrv_priv_t *data);
int urma_cmd_free_token_id(urma_token_id_t *token);
#endif
