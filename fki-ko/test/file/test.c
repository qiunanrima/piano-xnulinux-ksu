/* SPDX-License-Identifier: GPL-2.0-only */
/* Deterministic host file tests: no kernel, devices, or guest data. */
#include <assert.h>
#include <errno.h>
#include <limits.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

/* Linux API stubs used by the unmodified host file implementation. */
typedef uint64_t fki_u64;
#define loff_t test_loff_t
#define ssize_t test_ssize_t
typedef long long loff_t;
typedef intptr_t ssize_t;
typedef unsigned int fmode_t;
#define FMODE_READ 1U
#define FMODE_WRITE 2U
#define FMODE_PREAD 4U
#define FMODE_PWRITE 8U
#define FMODE_CAN_READ 16U
#define FMODE_CAN_WRITE 32U
#define O_APPEND 1U
#define O_DIRECT 2U
#define O_RDWR 4U
#define O_RDONLY 0U
#define O_LARGEFILE 0U
#define PF_KTHREAD 1U
#define GFP_KERNEL 0
#define ITER_SOURCE 1
#define ITER_DEST 0
#define EXPORT_SYMBOL(name)
#define READ_ONCE(x) (x)
#define IS_ERR(x) (!(x))
#define min(a, b) ((a) < (b) ? (a) : (b))
#define pr_err(...) ((void)0)
#define xchg(p, v) __atomic_exchange_n((p), (v), __ATOMIC_SEQ_CST)
#define cmpxchg(p, old, value) __extension__ ({ \
    __typeof__(*(p)) expected = (old); \
    __atomic_compare_exchange_n((p), &expected, (value), false, \
                                __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST); \
    expected; \
})
struct inode { unsigned int i_mode; };
struct address_space { struct inode *host; };
struct file_operations { int read_iter, write_iter; };
struct file {
    fmode_t f_mode;
    unsigned int f_flags;
    struct file_operations *f_op;
    struct address_space *f_mapping;
};
struct kvec { void *iov_base; unsigned long iov_len; };
struct iov_iter { void *buf; unsigned long len; };
static struct { unsigned int flags; } task;
#define current (&task)
static struct inode inode = { S_IFREG };
static struct address_space mapping = { &inode };
static struct file_operations ops = { 1, 1 };
static struct file backing = { 63U, 0, &ops, &mapping };
static int irqs_off = 1, preempt_off = 1;
static unsigned int allocs, frees, live, file_puts, fsyncs, io_calls;
static unsigned long allocation_size;
static bool fail_alloc;
static void *live_buffers[8];
static long replies[8];
static unsigned int reply_count;
static unsigned long expected_offset;
static void (*during_io)(void *);
static void *active_handle;
#if FKI_GKI
static bool nested_failure;
#endif

static void linux_context(void) { assert(!irqs_off && !preempt_off); }
static void local_irq_enable(void) { assert(irqs_off); irqs_off = 0; }
static void local_irq_disable(void) { assert(!irqs_off); irqs_off = 1; }
static void preempt_enable(void) { assert(preempt_off); preempt_off = 0; }
static void preempt_disable(void) { assert(!preempt_off); preempt_off = 1; }
static void *kvmalloc(unsigned long size, int flags)
{
    void *p;
    (void)flags;
    linux_context();
    allocs++;
    allocation_size = size;
    if (fail_alloc)
        return NULL;
    p = malloc(size ? size : 1);
    assert(p && live < 8);
    live_buffers[live++] = p;
    return p;
}
static void kvfree(void *p)
{
    unsigned int i;
    if (!p)
        return;
    linux_context();
    for (i = 0; i < live; i++) {
        if (live_buffers[i] == p) {
            live_buffers[i] = live_buffers[--live];
            frees++;
            free(p);
            return;
        }
    }
    assert(!"free of unowned buffer");
}
#if FKI_GKI
static inline void *kmalloc(size_t size, int flags) { (void)flags; return malloc(size); }
static inline void kfree(void *p) { free(p); }
static inline struct inode *file_inode(struct file *f) { return f->f_mapping->host; }
static inline struct file *fget(unsigned int fd) { return fd == 3 ? &backing : NULL; }
#endif
static long i_size_read(struct inode *i) { (void)i; return 1 << 20; }
static void fput(struct file *f) { assert(f == &backing); file_puts++; }
#if FKI_GKI
static inline int kstrtouint(const char *s, unsigned int base, unsigned int *out)
{
    char *end;
    unsigned long n = strtoul(s, &end, base);
    if (*end || n > UINT_MAX)
        return -EINVAL;
    *out = n;
    return 0;
}
static inline void iov_iter_kvec(struct iov_iter *it, int dir, struct kvec *v,
                          unsigned int nr, unsigned long len)
{
    (void)dir;
    assert(nr == 1 && v->iov_len == len);
    it->buf = v->iov_base;
    it->len = len;
}
static inline void file_start_write(struct file *f) { (void)f; linux_context(); }
static inline void file_end_write(struct file *f) { (void)f; linux_context(); }
#endif
static ssize_t transfer(struct file *f, void *buf, unsigned long len, loff_t *pos, int write)
{
    long r;
    linux_context();
    assert(f == &backing && (unsigned long)*pos == expected_offset);
    io_calls++;
    r = reply_count ? replies[--reply_count] : (long)len;
    assert(r <= (long)len);
    if (during_io) {
        void (*hook)(void *) = during_io;
        during_io = NULL;
        hook(buf);
    }
    if (r > 0) {
        if (write) {
            for (long i = 0; i < r; i++)
                assert(((unsigned char *)buf)[i] == 0x5a);
        } else {
            memset(buf, 0x5a, r);
        }
        *pos += r;
        expected_offset += r;
    }
    return r;
}
#if FKI_GKI
static inline ssize_t vfs_iter_read(struct file *f, struct iov_iter *it, loff_t *p, int flags)
{ (void)flags; return transfer(f, it->buf, it->len, p, 0); }
static inline ssize_t vfs_iter_write(struct file *f, struct iov_iter *it, loff_t *p, int flags)
{ (void)flags; return transfer(f, it->buf, it->len, p, 1); }
#else
static inline ssize_t kernel_read(struct file *f, void *b, unsigned long n, loff_t *p)
{ return transfer(f, b, n, p, 0); }
static inline ssize_t kernel_write(struct file *f, const void *b, unsigned long n, loff_t *p)
{ return transfer(f, (void *)b, n, p, 1); }
static inline struct file *filp_open(const char *p, int flags, int mode)
{ (void)p; (void)flags; (void)mode; return &backing; }
static inline void filp_close(struct file *f, void *unused) { (void)unused; fput(f); }
#endif
static int vfs_fsync(struct file *f, int datasync)
{ linux_context(); assert(f == &backing && datasync == 0); fsyncs++; return -EIO; }
static void fki_linux_runs(void (*fn)(void *), void *arg)
{ assert(irqs_off && preempt_off); fn(arg); assert(irqs_off && preempt_off); }

static void *checked_memcpy(void *dst, const void *src, size_t len)
{
    assert(irqs_off && preempt_off);
    return memcpy(dst, src, len);
}
#define memcpy checked_memcpy
#include "file_impl.h"
#undef memcpy

static unsigned char guest[1 << 20];
static long rw(void *h, int write, unsigned long len)
{
    long ret;
    expected_offset = 123;
    ret = fki_file_rw(h, write, guest, len, 123);
    assert(irqs_off && preempt_off);
    return ret;
}
static void close_handle(void *h)
{
    local_irq_enable(); preempt_enable();
    fki_file_close(h);
    preempt_disable(); local_irq_disable();
    assert(live == 0);
}
#if FKI_GKI
static void nested_io(void *outer)
{
    unsigned long saved_offset = expected_offset;
    unsigned char nested[4096];
    struct fki_gki_file *h = active_handle;
    void *cached;
    assert(h->bounce == NULL);
    preempt_disable(); local_irq_disable();
    expected_offset = 0;
    if (nested_failure) {
        fail_alloc = true;
        assert(fki_file_rw(h, 0, nested, sizeof(nested), 0) == -ENOMEM);
        fail_alloc = false;
        assert(h->bounce == NULL && live == 1);
        local_irq_enable(); preempt_enable();
        expected_offset = saved_offset;
        return;
    }
    assert(fki_file_rw(h, 0, nested, sizeof(nested), 0) == sizeof(nested));
    cached = h->bounce;
    assert(cached && cached != outer && live == 2);
    for (unsigned int i = 0; i < sizeof(nested); i++)
        assert(nested[i] == 0x5a);
    local_irq_enable(); preempt_enable();
    expected_offset = saved_offset;
}
#endif
int main(void)
{
    void *h = fki_file_open("fd:3", 1, NULL);
    unsigned int before;
    assert(h && allocs == 0);
    assert(task.flags == 0);
    (void)active_handle;
    memset(guest, 0x5a, sizeof(guest));
#if FKI_GKI
    assert(rw(h, 0, 0) == 0 && allocs == 0);
    /* pwrite and sync never populate the bounce cache. */
    local_irq_enable(); preempt_enable();
    expected_offset = 0;
    assert(fki_file_pwrite(h, guest, 4096, 0) == 4096);
    preempt_disable(); local_irq_disable();
    assert(fki_file_sync(h) == -EIO && fsyncs == 1 && allocs == 0);
    fail_alloc = true;
    assert(rw(h, 0, 4096) == -ENOMEM && live == 0);
    fail_alloc = false;
    before = allocs;
    assert(rw(h, 0, 4096) == 4096);
    assert(allocs == before + 1 && live == 1 && allocation_size == FKI_FILE_CHUNK);
    for (int i = 0; i < 4; i++) {
        assert(rw(h, i & 1, sizeof(guest)) == sizeof(guest));
        assert(rw(h, i & 1, 4096) == 4096);
    }
    assert(allocs == before + 1 && frees == 0);
    /* No allocation is needed even when the allocator now fails. */
    fail_alloc = true;
    assert(rw(h, 0, 4096) == 4096);
    fail_alloc = false;
    active_handle = h;
    during_io = nested_io;
    assert(rw(h, 0, 4096) == 4096);
    assert(allocs == before + 2 && frees == 1 && live == 1);
    nested_failure = true;
    during_io = nested_io;
    assert(rw(h, 0, 4096) == 4096);
    assert(allocs == before + 3 && frees == 1 && live == 1);
    nested_failure = false;
    before++;
    /* Short read/write, EOF, first error and error after a complete chunk. */
    for (int write = 0; write < 2; write++) {
        replies[0] = 17; reply_count = 1;
        memset(guest, write ? 0x5a : 0xa5, sizeof(guest));
        assert(rw(h, write, 4096) == 17);
        if (!write) {
            assert(guest[16] == 0x5a && guest[17] == 0xa5);
            memset(guest, 0x5a, sizeof(guest));
        }
        replies[0] = 0; reply_count = 1;
        assert(rw(h, write, 4096) == 0);
        replies[0] = -EIO; reply_count = 1;
        assert(rw(h, write, 4096) == -EIO);
        replies[0] = -EIO; replies[1] = FKI_FILE_CHUNK; reply_count = 2;
        assert(rw(h, write, sizeof(guest)) == FKI_FILE_CHUNK);
        assert(live == 1 && allocs == before + 2);
    }
    before = io_calls;
    assert(fki_file_rw(h, 0, NULL, 1, 0) == -EINVAL);
    assert(fki_file_rw(h, 0, guest, 1, LLONG_MAX) == -EINVAL);
    assert(fki_file_rw(h, 0, guest, 0, UINT64_MAX) == -EINVAL);
    backing.f_flags = O_DIRECT;
    assert(rw(h, 0, 4096) == -EINVAL);
    backing.f_flags = 0;
    assert(io_calls == before);
    close_handle(h);
    /* Failed first I/O still returns its allocated buffer to close. */
    h = fki_file_open("fd:3", 0, NULL);
    assert(h);
    before = allocs;
    assert(rw(h, 1, 4096) == -EBADF && allocs == before);
    replies[0] = -EIO; reply_count = 1;
    assert(rw(h, 0, 4096) == -EIO && live == 1);
    close_handle(h);
    h = fki_file_open("fd:3", 1, NULL);
    before = allocs;
    local_irq_enable(); preempt_enable();
    expected_offset = 0;
    assert(fki_file_pwrite(h, guest, 4096, 0) == 4096);
    preempt_disable(); local_irq_disable();
    close_handle(h);
    assert(allocs == before);
    assert(allocs == frees + 2); /* Two deliberate allocation failures. */
    puts("GKI file tests passed: reuse, exclusive checkout, cleanup, checks, sync");
#else
    before = allocs;
    assert(rw(h, 0, 4096) == 4096 && allocation_size == 4096);
    assert(rw(h, 1, sizeof(guest)) == sizeof(guest));
    assert(allocs == before + 2 && frees == 2 && live == 0);
    close_handle(h);
    puts("non-GKI file tests passed: per-call allocation and cleanup");
#endif
    return 0;
}
