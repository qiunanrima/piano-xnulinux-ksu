/* SPDX-License-Identifier: APSL-2.0 */
#ifndef LINUX64_M2_BOOT_H
#define LINUX64_M2_BOOT_H

/* Optional v1 handoff for software bookkeeping only. No host PA, mapping or
 * permission is supplied here. Only the loader can register its own allocation. */
#define LINUX64_M2_QUERY 0x4d32505400010000ULL
#define LINUX64_M2_READY 0x4d32505400010002ULL
#define LINUX64_M2_PA0   0x800000000ULL
#define LINUX64_M2_GRAN  4096ULL

struct linux64_m2_domain {
	unsigned long long state, va, pa, bytes, first;
};

static inline int
linux64_m2_valid(const struct linux64_m2_domain *d)
{
	return d && d->state == LINUX64_M2_READY && d->va && d->pa == LINUX64_M2_PA0 &&
	    !((d->va | d->pa | d->bytes | d->first) & (LINUX64_M2_GRAN - 1)) &&
	    d->bytes >= LINUX64_M2_GRAN && d->bytes <= ~0ULL - d->va &&
	    d->bytes <= ~0ULL - d->pa && d->first > d->pa &&
	    d->first - d->pa <= d->bytes - LINUX64_M2_GRAN;
}

/* No partial registration. The caller separately checks the loaded data
 * symbol, ABI, image size and that args describe the actual allocation. */
static inline int
linux64_m2_register(struct linux64_m2_domain *slot, int mode, int el0,
    unsigned long long va, unsigned long long pa, unsigned long long bytes,
    unsigned long long first)
{
	struct linux64_m2_domain d = { LINUX64_M2_READY, va, pa, bytes, first };
	if (!slot || mode != 2 || el0 || slot->state != LINUX64_M2_QUERY ||
	    slot->va || slot->pa || slot->bytes || slot->first || !linux64_m2_valid(&d)) {
		return 0;
	}
	*slot = d;
	return 1;
}

static inline int
linux64_m2_matches(const struct linux64_m2_domain *d, int hosted, int el0,
    unsigned long long granule, unsigned long long va, unsigned long long pa,
    unsigned long long bytes, unsigned long long first)
{
	return hosted && !el0 && granule == LINUX64_M2_GRAN && linux64_m2_valid(d) &&
	    d->va == va && d->pa == pa && d->bytes == bytes && d->first == first;
}

/* The input must be the exact page just returned by alloc_ptpage, not merely
 * some page in the region. A false result must never fall back to host PA. */
static inline int
linux64_m2_new_page(const struct linux64_m2_domain *d, unsigned long long va,
    unsigned long long after, unsigned long long *out)
{
	unsigned long long delta, pa;
	if (!out || !linux64_m2_valid(d) || (va & (LINUX64_M2_GRAN - 1)) || va < d->va) {
		return 0;
	}
	delta = va - d->va;
	if (delta > d->bytes - LINUX64_M2_GRAN) {
		return 0;
	}
	pa = d->pa + delta;
	if (pa < d->first || after != pa + LINUX64_M2_GRAN) {
		return 0;
	}
	*out = pa;
	return 1;
}
#endif
