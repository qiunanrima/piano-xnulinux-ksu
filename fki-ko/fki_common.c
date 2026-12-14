// SPDX-License-Identifier: GPL-2.0-only
/*
 * Foreign kernel interface, version 1 (architecture-independent core).
 * See fki.h.
 *
 * Exports are plain EXPORT_SYMBOL on purpose: this file defines a narrow,
 * stable, semantic interface of its own, and nothing behind it is
 * re-exported.
 */
#include "fki.h"
#include "fki_internal.h"
#include <linux/cpumask.h>
#include <linux/delay.h>
#include <linux/err.h>
#include <linux/etherdevice.h>
#include <linux/firmware.h>
#include <linux/file.h>
#include <linux/fs.h>
#include <linux/hrtimer.h>
#include <linux/irqflags.h>
#include <linux/kthread.h>
#include <linux/kstrtox.h>
#include <linux/limits.h>
#include <linux/math64.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/preempt.h>
#include <linux/printk.h>
#include <linux/random.h>
#include <linux/sched.h>
#include <linux/sched/signal.h>
#include <linux/skbuff.h>
#include <linux/slab.h>
#include <linux/smp.h>
#include <linux/timekeeping.h>
#include <linux/uio.h>

#if IS_ENABLED(CONFIG_MODULE_SIG_PROTECT)
#define FKI_GKI 1
#else
#define FKI_GKI 0
#endif

int fki_version(void)
{
	return FKI_VERSION;
}
EXPORT_SYMBOL(fki_version);

void fki_log(const char *s, unsigned long len)
{
	pr_info("fki: %.*s\n", (int)len, s);
}
EXPORT_SYMBOL(fki_log);

/* what an operator must see even with the console quiet (an XNU panic, a CPU gone silent): KERN_ALERT */
void fki_log_alert(const char *s, unsigned long len)
{
	pr_alert("fki: %.*s\n", (int)len, s);
}
EXPORT_SYMBOL(fki_log_alert);

int fki_blob_get(const char *name, const void **data, unsigned long *size, void **handle)
{
	const struct firmware *fw;
	int err = request_firmware(&fw, name, NULL);

	if (err)
		return err;
	*data = fw->data;
	*size = fw->size;
	*handle = (void *)fw;
	return 0;
}
EXPORT_SYMBOL(fki_blob_get);

void fki_blob_put(void *handle)
{
	release_firmware(handle);
}
EXPORT_SYMBOL(fki_blob_put);

void fki_random(void *buf, unsigned long len)
{
	get_random_bytes(buf, len);
}
EXPORT_SYMBOL(fki_random);

int fki_random_wait(void)
{
#if FKI_GKI
	return rng_is_initialized() ? 0 : -EAGAIN;
#else
	return wait_for_random_bytes();
#endif
}
EXPORT_SYMBOL(fki_random_wait);

static int cpu_list[NR_CPUS];
static int cpu_list_n;
module_param_array(cpu_list, int, &cpu_list_n, 0444);

int fki_cpu_map(int cpu)
{
	if (!cpu_list_n)
		return cpu;
	return cpu >= 0 && cpu < cpu_list_n ? cpu_list[cpu] : -1;
}

int fki_bind_cpu(int cpu)
{
	cpu = fki_cpu_map(cpu);
	if (cpu < 0 || cpu >= nr_cpu_ids || !cpu_online(cpu))
		return -EINVAL;
	return set_cpus_allowed_ptr(current, cpumask_of(cpu));
}
EXPORT_SYMBOL(fki_bind_cpu);

int fki_num_cpus(void)
{
	return cpu_list_n ? cpu_list_n : num_online_cpus();
}
EXPORT_SYMBOL(fki_num_cpus);

void *fki_thread_start(int (*fn)(void *), void *arg, int cpu, const char *name)
{
	struct task_struct *t;

	cpu = fki_cpu_map(cpu);
	if (cpu < 0 || cpu >= nr_cpu_ids || !cpu_online(cpu))
		return NULL;
	t = kthread_create(fn, arg, "%s", name);
	if (IS_ERR(t))
		return NULL;
	kthread_bind(t, cpu);
	get_task_struct(t);
	wake_up_process(t);
	return t;
}
EXPORT_SYMBOL(fki_thread_start);

void fki_thread_stop(void *thread)
{
	if (thread) {
		kthread_stop(thread);
		put_task_struct(thread);
	}
}
EXPORT_SYMBOL(fki_thread_stop);

int fki_thread_should_stop(void)
{
	return kthread_should_stop();
}
EXPORT_SYMBOL(fki_thread_should_stop);

int fki_fatal_signal_pending(void)
{
	return fatal_signal_pending(current);
}
EXPORT_SYMBOL(fki_fatal_signal_pending);

void fki_thread_wait(const volatile unsigned long *flag)
{
	for (;;) {
		set_current_state(TASK_INTERRUPTIBLE);
		if (READ_ONCE(*flag) || kthread_should_stop())
			break;
		schedule();
	}
	__set_current_state(TASK_RUNNING);
}
EXPORT_SYMBOL(fki_thread_wait);

void fki_thread_wake(void *thread)
{
	if (thread)
		wake_up_process(thread);
}
EXPORT_SYMBOL(fki_thread_wake);

void fki_msleep(unsigned int ms)
{
	unsigned long t = msecs_to_jiffies(ms) + 1;

	while (t)
		t = schedule_timeout_idle(t);
}
EXPORT_SYMBOL(fki_msleep);

/* ---- running Linux from inside fki_enter() ---- */

struct fki_runs {
	void (*fn)(void *);
	void *arg;
};

/* fn runs with interrupts on and turns them off again; then, before the foreign kernel resumes, fki_fpsimd_forget */
static void fki_runs_then_forget(void *p)
{
	struct fki_runs *r = p;

	r->fn(r->arg);
	local_irq_enable();
	fki_fpsimd_forget();
	local_irq_disable();
}

static void fki_linux_runs(void (*fn)(void *), void *arg)
{
	struct fki_runs r = { fn, arg };

	fki_arch_linux_runs(fki_runs_then_forget, &r);
}

void fki_linux_runs_ext(void (*fn)(void *), void *arg)
{
	fki_linux_runs(fn, arg);
}

struct fki_idle_args { fki_u64 ns; const volatile unsigned int *wake; };

static struct task_struct *fki_idle_task[NR_CPUS];	/* the task sleeping in fki_idle_until on each CPU, for wakeups */
static atomic_t fki_event_bits;				/* host events raised and not taken yet (fki_events) */

static void fki_idle_body(void *p)
{
	struct fki_idle_args *a = p;
	ktime_t t = ns_to_ktime(a->ns);

	local_irq_enable();
	preempt_enable();
	set_current_state(TASK_IDLE);
	WRITE_ONCE(fki_idle_task[smp_processor_id()], current);
	smp_mb();	/* pairs with fki_kick_cpu: it sees this task, or this sees the word (or the host event) it set first */
	if ((!a->wake || !READ_ONCE(*a->wake)) && !(smp_processor_id() == fki_cpu_map(0) && atomic_read(&fki_event_bits))) {
#if FKI_GKI
		schedule_hrtimeout(&t, HRTIMER_MODE_REL);
#else
		schedule_hrtimeout_range(&t, 50000, HRTIMER_MODE_REL);
#endif
	}
	__set_current_state(TASK_RUNNING);
	WRITE_ONCE(fki_idle_task[smp_processor_id()], NULL);
	preempt_disable();
	local_irq_disable();
}

static void fki_yield_body(void *p)
{
	local_irq_enable();
	preempt_enable();
	cond_resched();
	preempt_disable();
	local_irq_disable();
}

void fki_idle_until(fki_u64 counter_deadline, fki_u64 max_ns, const volatile unsigned int *wake)
{
	u64 now = fki_counter(), freq = fki_counter_frequency(), ns;
	struct fki_idle_args a;

	if (counter_deadline <= now) {
		/* already due: still let Linux take its interrupts and reschedule (an idle loop that never sleeps starves it) */
		fki_linux_runs(fki_yield_body, NULL);
		return;
	}
	ns = div64_u64((counter_deadline - now) * 1000000ULL, freq) * 1000ULL;
	if (ns > max_ns)
		ns = max_ns;
	a.ns = ns;
	a.wake = wake;
	fki_linux_runs(fki_idle_body, &a);
}
EXPORT_SYMBOL(fki_idle_until);

void fki_yield(void)
{
	fki_linux_runs(fki_yield_body, NULL);
}
EXPORT_SYMBOL(fki_yield);

/*
 * Make the foreign kernel on a CPU look at what another CPU left for it: wake it if it sleeps in fki_idle_until,
 * otherwise interrupt that CPU (its user code runs with interrupts on; its kernel looks where it enables its own).
 * Callable with interrupts off.
 */
static atomic_t fki_kick_claimed[NR_CPUS];
static void fki_kick_fn(void *unused) { atomic_set_release(&fki_kick_claimed[smp_processor_id()], 0); }
static DEFINE_PER_CPU(call_single_data_t, fki_kick_csd);

void fki_kick_cpu(int cpu)
{
	struct task_struct *t;

	cpu = fki_cpu_map(cpu);
	if (cpu < 0 || cpu >= nr_cpu_ids)
		return;
	smp_mb();	/* the caller's pending word before the idle task: pairs with fki_idle_body */
	t = READ_ONCE(fki_idle_task[cpu]);
	if (t)
		wake_up_process(t);
	else if (cpu != smp_processor_id() && atomic_cmpxchg_acquire(&fki_kick_claimed[cpu], 0, 1) == 0) {
		/* irq_work_queue_on is not exported; an IPI already on its way (claimed) is just as good */
		if (smp_call_function_single_async(cpu, per_cpu_ptr(&fki_kick_csd, cpu)))
			atomic_set_release(&fki_kick_claimed[cpu], 0);
	}
}
EXPORT_SYMBOL(fki_kick_cpu);

/* ---- host events ---- */

/*
 * From any Linux context: the events are pending, and the foreign kernel's first CPU is made to look. Raised on that
 * CPU itself there is nothing to wake or interrupt: the foreign kernel is off it, inside a call of fki's that let Linux
 * run, and asks for its events (fki_events) when that call returns.
 */
void fki_event_raise(unsigned int events)
{
	atomic_or(events, &fki_event_bits);
	preempt_disable();	/* fki_kick_cpu() asks which CPU this is */
	fki_kick_cpu(0);
	preempt_enable();
}

unsigned int fki_events(void)
{
	return atomic_read(&fki_event_bits) ? atomic_xchg(&fki_event_bits, 0) : 0;
}
EXPORT_SYMBOL(fki_events);

void fki_realtime(fki_u64 *sec, fki_u64 *nsec)
{
	struct timespec64 ts;

	ktime_get_real_ts64(&ts);
	*sec = ts.tv_sec;
	*nsec = ts.tv_nsec;
}
EXPORT_SYMBOL(fki_realtime);

/*
 * A virtual Ethernet link to the foreign kernel: the Linux netdev "xnu0". What Linux transmits on xnu0 is queued for
 * the foreign kernel (fki_net_recv); what the foreign kernel sends (fki_net_send) arrives on xnu0 as received frames.
 */
#define FKI_NET_QLEN 1024
static struct net_device *fki_netdev;
static struct sk_buff_head fki_net_rxq;	/* Linux -> foreign */

static netdev_tx_t fki_net_xmit(struct sk_buff *skb, struct net_device *dev)
{
	int first = fki_cpu_map(0);	/* the foreign kernel's first CPU: Linux's CPU 0, or the first of cpu_list */
	struct task_struct *t;

	if (skb_queue_len(&fki_net_rxq) >= FKI_NET_QLEN) {
		dev->stats.tx_dropped++;
		dev_kfree_skb_any(skb);
		return NETDEV_TX_OK;
	}
	dev->stats.tx_packets++;
	dev->stats.tx_bytes += skb->len;
	skb_queue_tail(&fki_net_rxq, skb);
	t = first >= 0 && first < nr_cpu_ids ? READ_ONCE(fki_idle_task[first]) : NULL;
	if (t)
		wake_up_process(t);	/* the foreign kernel's first CPU is idle: let it see the frame now */
	return NETDEV_TX_OK;
}

static int fki_net_up(struct net_device *dev) { netif_start_queue(dev); return 0; }
static int fki_net_down(struct net_device *dev) { netif_stop_queue(dev); return 0; }

static const struct net_device_ops fki_net_ops = {
	.ndo_open = fki_net_up,
	.ndo_stop = fki_net_down,
	.ndo_start_xmit = fki_net_xmit,
	.ndo_set_mac_address = eth_mac_addr,
	.ndo_validate_addr = eth_validate_addr,
};

struct fki_net_io { const void *in; void *out; unsigned long len; long result; };

static void fki_net_send_body(void *p)
{
	struct fki_net_io *io = p;
	struct sk_buff *skb;

	io->result = -ENODEV;
	if (!fki_netdev || io->len < ETH_HLEN || io->len > ETH_FRAME_LEN + 4)
		return;
	skb = netdev_alloc_skb(fki_netdev, io->len + NET_IP_ALIGN);
	if (!skb) {
		fki_netdev->stats.rx_dropped++;
		io->result = -ENOMEM;
		return;
	}
	skb_reserve(skb, NET_IP_ALIGN);
	skb_put_data(skb, io->in, io->len);
	skb->protocol = eth_type_trans(skb, fki_netdev);
	fki_netdev->stats.rx_packets++;
	fki_netdev->stats.rx_bytes += io->len;
	local_irq_enable();	/* netif_rx re-enables bottom halves, which must not happen with interrupts off */
	netif_rx(skb);
	local_irq_disable();
	io->result = io->len;
}

long fki_net_send(const void *frame, unsigned long len)
{
	struct fki_net_io io = { .in = frame, .len = len };

	fki_linux_runs(fki_net_send_body, &io);
	return io.result;
}
EXPORT_SYMBOL(fki_net_send);

static void fki_net_recv_body(void *p)
{
	struct fki_net_io *io = p;
	struct sk_buff *skb = skb_dequeue(&fki_net_rxq);

	io->result = 0;
	if (!skb)
		return;
	if (skb->len > io->len) {
		io->result = -EMSGSIZE;
	} else if (skb_copy_bits(skb, 0, io->out, skb->len) == 0) {
		io->result = skb->len;
	} else {
		io->result = -EIO;
	}
	dev_consume_skb_any(skb);
}

long fki_net_recv(void *buf, unsigned long len)
{
	struct fki_net_io io = { .out = buf, .len = len };

	fki_linux_runs(fki_net_recv_body, &io);
	return io.result;
}
EXPORT_SYMBOL(fki_net_recv);

long fki_net_pending(void)
{
	return skb_queue_len(&fki_net_rxq);
}
EXPORT_SYMBOL(fki_net_pending);

/* ---- host file backing store ---- */

#if FKI_GKI
struct fki_gki_file {
	struct file *file;
	bool writable;
	void *bounce;
};

/*
 * Positional, buffered I/O only; use VFS checks and the inherited file's permissions.
 * The loader must not change O_APPEND/O_DIRECT through this shared open file
 * description while FKI uses it: checking f_flags cannot serialize F_SETFL.
 */
static int fki_gki_file_check(struct file *f, int write)
{
	fmode_t mode = write ? FMODE_WRITE : FMODE_READ;
	fmode_t positional = write ? FMODE_PWRITE : FMODE_PREAD;
	fmode_t capable = write ? FMODE_CAN_WRITE : FMODE_CAN_READ;

	if (!(f->f_mode & mode))
		return -EBADF;
	if (!S_ISREG(file_inode(f)->i_mode) && !S_ISBLK(file_inode(f)->i_mode))
		return -EINVAL;
	if (!(f->f_mode & positional) || !(f->f_mode & capable) ||
	    (write ? !f->f_op->write_iter : !f->f_op->read_iter) ||
	    (READ_ONCE(f->f_flags) & (O_APPEND | O_DIRECT)))
		return -EINVAL;
	return 0;
}

static int fki_gki_file_range(unsigned long len, fki_u64 off)
{
	return off > LLONG_MAX || len > LONG_MAX || len > LLONG_MAX - off ? -EINVAL : 0;
}

static ssize_t fki_gki_file_io(struct file *f, int write, void *buf,
			     unsigned long len, loff_t *pos)
{
	struct kvec vec = { .iov_base = buf, .iov_len = len };
	struct iov_iter iter;
	ssize_t ret;
	int err = fki_gki_file_check(f, write);

	if (err)
		return err;
	iov_iter_kvec(&iter, write ? ITER_SOURCE : ITER_DEST, &vec, 1, len);
	if (!write)
		return vfs_iter_read(f, &iter, pos, 0);
	file_start_write(f);
	ret = vfs_iter_write(f, &iter, pos, 0);
	file_end_write(f);
	return ret;
}
#endif

/* GKI handles retain both a file reference and the access requested through FKI. */
static struct file *fki_file_resolve(void *handle, int write)
{
#if FKI_GKI
	struct fki_gki_file *h = handle;

	if (!h || (write && !h->writable))
		return NULL;
	return h->file;
#else
	return handle;
#endif
}

void *fki_file_open(const char *path, int writable, fki_u64 *size)
{
#if FKI_GKI
	struct fki_gki_file *h;
	struct file *f;
	const char *p;
	unsigned int fd;

	/* Inherited descriptors must be resolved in the loader task, before handing off to helper threads. */
	if (current->flags & PF_KTHREAD) {
		pr_err("fki: GKI fd backing stores must be opened by the loading process, before starting helper kernel threads\n");
		return NULL;
	}
	if (!path || strncmp(path, "fd:", 3) || !path[3] ||
	    (writable != 0 && writable != 1))
		goto bad_fd;
	p = path + 3;
	if (p[strspn(p, "0123456789")] || kstrtouint(p, 10, &fd) || fd > INT_MAX)
		goto bad_fd;
	f = fget(fd);
	if (!f) {
		pr_err("fki: GKI backing fd %u is not open in the loading process\n", fd);
		return NULL;
	}
	if (fki_gki_file_check(f, 0) || (writable && fki_gki_file_check(f, 1))) {
		pr_err("fki: GKI backing fd %u requires a readable, seekable regular file or block device with buffered iter I/O%s\n",
		       fd, writable ? " and write access" : "");
		fput(f);
		return NULL;
	}
	h = kmalloc(sizeof(*h), GFP_KERNEL);
	if (!h) {
		fput(f);
		return NULL;
	}
	h->file = f;
	h->writable = writable;
	h->bounce = NULL;
	if (size)
		*size = i_size_read(f->f_mapping->host);
	return h;

bad_fd:
	pr_err("fki: GKI backing stores require fd:N (a nonnegative decimal descriptor inherited by the loading process)\n");
	return NULL;
#else
	struct file *f = filp_open(path, (writable ? O_RDWR : O_RDONLY) | O_LARGEFILE, 0);

	if (IS_ERR(f))
		return NULL;
	if (size)	/* the mapping's host: a block device's own size (a device node's inode says 0) */
		*size = i_size_read(f->f_mapping->host);
	return f;
#endif
}
EXPORT_SYMBOL(fki_file_open);

#define FKI_FILE_CHUNK (256UL << 10)

static long fki_file_rw_body(void *file, int write, void *buf, unsigned long len, fki_u64 off);
struct fki_file_args { void *file; int write; void *buf; unsigned long len; fki_u64 off; long ret; };
static void fki_file_rw_thunk(void *p)
{
	struct fki_file_args *a = p;
	a->ret = fki_file_rw_body(a->file, a->write, a->buf, a->len, a->off);
}

long fki_file_rw(void *file, int write, void *buf, unsigned long len, fki_u64 off)
{
	struct fki_file_args a = { file, write, buf, len, off, -EIO };
	struct file *f = fki_file_resolve(file, write);

	if (!f || (write && !(f->f_mode & FMODE_WRITE)))
		return -EBADF;
#if FKI_GKI
	if ((!buf && len) || fki_gki_file_range(len, off))
		return -EINVAL;
#endif
	fki_linux_runs(fki_file_rw_thunk, &a);
	return a.ret;
}
EXPORT_SYMBOL(fki_file_rw);

static long fki_file_rw_body(void *file, int write, void *buf, unsigned long len, fki_u64 off)
{
	struct file *f = fki_file_resolve(file, write);
	unsigned long done = 0;
	long ret = 0;
	void *bounce;
#if FKI_GKI
	struct fki_gki_file *h = file;

	if (!len)
		return 0;
#endif

	local_irq_enable();
	preempt_enable();
#if FKI_GKI
	/* One full chunk per cached buffer keeps checkout to a single atomic pointer. */
	bounce = xchg(&h->bounce, NULL);
	if (!bounce)
		bounce = kvmalloc(FKI_FILE_CHUNK, GFP_KERNEL);
#else
	bounce = kvmalloc(min(len, FKI_FILE_CHUNK), GFP_KERNEL);
#endif
	if (!bounce)
		ret = -ENOMEM;
	while (bounce && done < len) {
		unsigned long n = min(len - done, FKI_FILE_CHUNK);
		loff_t pos = off + done;
		ssize_t r;

		if (write) {
			preempt_disable(); local_irq_disable();
			memcpy(bounce, (char *)buf + done, n);
			local_irq_enable(); preempt_enable();
#if FKI_GKI
			r = fki_gki_file_io(f, 1, bounce, n, &pos);
#else
			r = kernel_write(f, bounce, n, &pos);
#endif
		} else {
#if FKI_GKI
			r = fki_gki_file_io(f, 0, bounce, n, &pos);
#else
			r = kernel_read(f, bounce, n, &pos);
#endif
			if (r > 0) {
				preempt_disable(); local_irq_disable();
				memcpy((char *)buf + done, bounce, r);
				local_irq_enable(); preempt_enable();
			}
		}
		if (r < 0) {
			ret = r;
			break;
		}
		done += r;
		if ((unsigned long)r < n)
			break;
	}
#if FKI_GKI
	/* Concurrent callers own separate buffers; only one is retained when idle. */
	if (bounce && cmpxchg(&h->bounce, NULL, bounce))
		kvfree(bounce);
#else
	kvfree(bounce);
#endif
	preempt_disable();
	local_irq_disable();
	return ret < 0 && !done ? ret : (long)done;
}

/* The arguments are on the foreign stack: read before Linux runs and written after, with IRQs and preemption off. */
static void fki_file_sync_thunk(void *p)
{
	struct fki_file_args *a = p;
	struct file *f = fki_file_resolve(a->file, 0);
	long ret;

	local_irq_enable();
	preempt_enable();
	ret = vfs_fsync(f, 0);
	preempt_disable();
	local_irq_disable();
	a->ret = ret;
}

long fki_file_sync(void *file)
{
	struct fki_file_args a = { .file = file, .ret = -EIO };

	if (!file)
		return -EBADF;
	fki_linux_runs(fki_file_sync_thunk, &a);
	return a.ret;
}
EXPORT_SYMBOL(fki_file_sync);

long fki_file_pwrite(void *file, const void *buf, unsigned long len, fki_u64 off)
{
	loff_t pos = off;
	struct file *f = fki_file_resolve(file, 1);

	if (!f || !(f->f_mode & FMODE_WRITE))
		return -EBADF;
#if FKI_GKI
	if ((!buf && len) || fki_gki_file_range(len, off))
		return -EINVAL;
	return fki_gki_file_io(f, 1, (void *)buf, len, &pos);
#else
	return kernel_write(f, buf, len, &pos);
#endif
}
EXPORT_SYMBOL(fki_file_pwrite);

void fki_file_close(void *file)
{
#if FKI_GKI
	struct fki_gki_file *h = file;

	if (h) {
		/* As with the file reference, all users must have stopped before close. */
		kvfree(h->bounce);
		fput(h->file);
		kfree(h);
	}
#else
	if (file)
		filp_close(file, NULL);
#endif
}
EXPORT_SYMBOL(fki_file_close);

/* ---- module init / exit ---- */

static int __init fki_init(void)
{
	struct net_device *dev;
	int err, cpu;

#if FKI_GKI
	if (!rng_is_initialized()) {
		pr_err("fki: random number generator is not initialized; retry module load once seeded\n");
		return -EAGAIN;
	}
#endif
	for_each_possible_cpu(cpu)
		INIT_CSD(per_cpu_ptr(&fki_kick_csd, cpu), fki_kick_fn, NULL);
	err = fki_arch_init();
	if (err)
		return err;
	err = fki_chan_init();
	if (err) {
		pr_err("fki: no byte channels (%d)\n", err);
		fki_arch_exit();
		return err;
	}
	skb_queue_head_init(&fki_net_rxq);
	err = fki_hostcall_init();
	if (err)
		pr_warn("fki: no /dev/xnu-hostcall (%d)\n", err);
	dev = alloc_etherdev(0);
	if (!dev)
		return 0;	/* no link; the rest of fki still works */
	strscpy(dev->name, "xnu0", IFNAMSIZ);
	dev->netdev_ops = &fki_net_ops;
	eth_hw_addr_random(dev);
	dev->min_mtu = 68;
	dev->max_mtu = ETH_DATA_LEN;
	err = register_netdev(dev);
	if (err) {
		free_netdev(dev);
		pr_warn("fki: no xnu0 link (%d)\n", err);
		return 0;
	}
	fki_netdev = dev;
	return 0;
}

static void __exit fki_exit(void)
{
	fki_hostcall_exit();
	fki_chan_exit();
	if (fki_netdev) {
		unregister_netdev(fki_netdev);
		free_netdev(fki_netdev);
		fki_netdev = NULL;
	}
	skb_queue_purge(&fki_net_rxq);
	fki_arch_exit();
}
module_init(fki_init);
module_exit(fki_exit);

MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("Foreign kernel interface v1");
