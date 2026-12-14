#!/system/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# KernelSU v3.2.5 standalone BusyBox ash and Android sh entry point.
PATH=/system/bin:/system/xbin
export PATH
LC_ALL=C
export LC_ALL
blockers=0
errors=0
block() { printf 'BLOCKER: %s\n' "$*"; blockers=$((blockers + 1)); }
unknown() { printf 'UNKNOWN: %s (missing or unreadable)\n' "$*"; }
internal() { printf 'ERROR: %s\n' "$*"; errors=$((errors + 1)); }
for tool in awk gzip uname getprop; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        internal "required command unavailable: $tool"
    fi
done
if [ "$errors" -ne 0 ]; then
    printf 'Report failed: internal errors=%s\n' "$errors"
    exit 1
fi
printf 'xnulinux read-only host report (native mode=3)\n'
release=$(uname -r 2>/dev/null)
arch=$(uname -m 2>/dev/null)
product=$(getprop ro.product.device 2>/dev/null)
android=$(getprop ro.build.version.release 2>/dev/null)
printf 'Kernel release: %s\nArchitecture: %s\nProduct: %s\nAndroid release: %s\n' "${release:-unknown}" "${arch:-unknown}" "${product:-unknown}" "${android:-unknown}"
[ -n "$release" ] || internal 'cannot read kernel release'
[ -n "$arch" ] || internal 'cannot read architecture'
[ -n "$product" ] || unknown 'product'
[ -n "$android" ] || unknown 'Android release'
case "$release" in 6.6.*-android15-*) ;; *) block 'expected Android15 GKI 6.6 kernel release' ;; esac
[ "$arch" = aarch64 ] || block 'expected aarch64 host'
# CAP_SYS_MODULE is bit 16: inspect the fifth hex digit from the right,
# avoiding shell integer overflow on a 64-bit capability mask.
cap=$(awk '$1 == "CapEff:" {print $2; exit}' 2>/dev/null </proc/self/status)
case "$cap" in
    ''|*[!0-9a-fA-F]*) unknown 'effective CAP_SYS_MODULE'; block 'effective capability could not be verified' ;;
    *) digit=$(printf '%s\n' "$cap" | awk '{if (length($0)>=5) print substr($0,length($0)-4,1); else print "0"}')
       case "$digit" in 1|3|5|7|9|b|B|d|D|f|F) printf 'Effective CAP_SYS_MODULE: yes\n' ;;
           *) printf 'Effective CAP_SYS_MODULE: no\n'; block 'module loading capability absent' ;; esac ;;
esac
disabled=$(awk 'NR == 1 {print; exit}' 2>/dev/null </proc/sys/kernel/modules_disabled)
printf 'modules_disabled: %s\n' "${disabled:-unknown}"
case "$disabled" in 0) ;; 1) block 'kernel module loading disabled' ;; *) unknown 'modules_disabled'; block 'module loading policy could not be verified' ;; esac
config=$(gzip -dc /proc/config.gz 2>/dev/null)
if [ "$?" -ne 0 ] || [ -z "$config" ]; then
    unknown '/proc/config.gz'; block 'mandatory kernel configuration could not be verified'
else
    for pair in ARM64:y ARM64_4K_PAGES:y ARM64_VA_BITS:48 PGTABLE_LEVELS:4 ARM64_PTR_AUTH:y MODULES:y MODVERSIONS:y CMA:y DMA_CMA:y; do
        key=${pair%:*}
        expected=${pair#*:}
        value=$(printf '%s\n' "$config" | awk -v key="CONFIG_$key" 'index($0,key "=")==1 {print substr($0,length(key)+2); exit} $0 == "# " key " is not set" {print "n"; exit}')
        printf 'CONFIG_%s=%s (required %s)\n' "$key" "${value:-unknown}" "$expected"
        [ "$value" = "$expected" ] || block "mode=3 requires CONFIG_$key=$expected"
    done
    pa=$(printf '%s\n' "$config" | awk '/^CONFIG_ARM64_PA_BITS=/ {sub(/^[^=]*=/, ""); print; exit}')
    printf 'CONFIG_ARM64_PA_BITS=%s (required <=48)\n' "${pa:-unknown}"
    case "$pa" in ''|*[!0-9]*|0) block 'physical address width could not be verified' ;;
        *) if [ "${#pa}" -gt 2 ] || [ "$pa" -gt 48 ]; then block 'mode=3 requires PA<=48'; fi ;;
    esac
fi
if [ -r /sys/kernel/kheaders.tar.xz ]; then
    printf 'kheaders: readable /sys/kernel/kheaders.tar.xz\n'
else
    unknown '/sys/kernel/kheaders.tar.xz'
fi
pac=$(awk '/^Features[ \t]*:/ {seen=1; a=0; g=0; for(i=2;i<=NF;i++) {if($i=="paca") a=1; if($i=="pacg") g=1} if(!a || !g) bad=1} END {if(!seen) print "unknown"; else if(bad) print "no"; else print "yes"}' 2>/dev/null </proc/cpuinfo)
printf 'Device PAC (paca and pacg on listed CPUs): %s\n' "${pac:-unknown}"
[ "$pac" = yes ] || block 'device PAC could not be confirmed'
modules=$(awk '{print $1}' 2>/dev/null </proc/modules)
if [ "$?" -ne 0 ]; then
    unknown '/proc/modules'
else
    for name in fki xnu; do
        if printf '%s\n' "$modules" | awk -v name="$name" '$0==name {found=1} END {exit !found}'; then
            printf 'Active module %s: yes\n' "$name"
        else
            printf 'Active module %s: no\n' "$name"
        fi
    done
fi
printf 'Memory: aggregate counters only; no contiguous RAM availability guarantee or gate.\n'
for field in MemAvailable CmaTotal CmaFree; do
    value=$(awk -v key="$field:" '$1==key && $2 ~ /^[0-9]+$/ && $3=="kB" {print $2 " kB"; exit}' 2>/dev/null </proc/meminfo)
    if [ -n "$value" ]; then printf '%s: %s (aggregate)\n' "$field" "$value"; else unknown "$field"; fi
done
# These are independent counters, not a contiguous allocation promise.
for field in pool_want pool_want_with_cma pool_avail pool_cma; do
    case "$field" in pool_want|pool_want_with_cma) kind=target ;; *) kind=actual ;; esac
    value=$(awk 'NR==1 && NF==1 && $1 ~ /^[0-9]+$/ {print $1}' 2>/dev/null <"/sys/module/gh_hugepage_reserve/parameters/$field")
    if [ -n "$value" ]; then
        printf 'gh_hugepage_reserve %s: %s x 2 MiB (%s)\n' "$field" "$value" "$kind"
    else
        unknown "gh_hugepage_reserve $field ($kind, counts in 2 MiB units)"
    fi
done
printf 'Unverified: EL1 execution, matching module ABI, private kernel services and contiguous allocation.\n'
printf 'This report does not establish bootability.\n'
if [ "$errors" -ne 0 ]; then
    printf 'Report failed: internal errors=%s; blockers=%s\n' "$errors" "$blockers"
    exit 1
fi
printf 'Report complete: blockers=%s\n' "$blockers"
exit 0
