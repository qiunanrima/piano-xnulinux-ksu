#!/system/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# KernelSU standalone ash may supply a display label; never interpret it.
PATH=/system/bin:/system/xbin
export PATH
LC_ALL=C
export LC_ALL
fail() { printf 'Probe failed: %s\n' "$*" >&2; exit 1; }
[ "$#" -le 1 ] || fail 'unexpected arguments'
for tool in dirname awk tr grep gzip uname getprop id sha256sum insmod rmmod mkdir rmdir rm; do
    command -v "$tool" >/dev/null 2>&1 || fail "required command unavailable: $tool"
done
MODDIR=$(CDPATH= cd -P -- "$(dirname -- "$0")" && pwd -P) || fail 'cannot locate module directory'
cd "$MODDIR" || fail 'cannot enter module directory'
# @PEER_ID@
# Atomic directory creation serializes Execute through cleanup. Never reclaim a
# stale lock automatically: another invocation may still own loaded modules.
mkdir "$MODDIR/.probe-lock" 2>/dev/null || fail 'probe locked; another invocation or interrupted cleanup needs attention'
fki_owned=0
xnu_owned=0
interrupted=0
cleanup() {
    result=$?
    trap - EXIT
    trap '' HUP INT TERM
    if [ "$xnu_owned" -eq 1 ]; then
        xnu_owned=0
        if ! rmmod xnu; then printf 'Probe failed: cannot unload own xnu\n' >&2; result=1; fi
        if present xnu; then printf 'Probe failed: own xnu remains present\n' >&2; result=1; fi
    fi
    if [ "$fki_owned" -eq 1 ]; then
        fki_owned=0
        if ! rmmod fki; then printf 'Probe failed: cannot unload own fki\n' >&2; result=1; fi
        if present fki; then printf 'Probe failed: own fki remains present\n' >&2; result=1; fi
    fi
    if [ "$interrupted" -ne 0 ]; then result=1; fi
    if ! rm -f "$MODDIR/.probe-lock/xnu.translated" "$MODDIR/.probe-lock/xnu.records"; then printf 'Probe failed: cannot remove parameter records\n' >&2; result=1; fi
    if ! rmdir "$MODDIR/.probe-lock"; then printf 'Probe failed: cannot release lock\n' >&2; result=1; fi
    if [ "$result" -eq 0 ]; then
        printf 'Probe passed: fki and xnu loaded normally; xnu probe_only=1 confirmed a new handshake; both unloaded. No XNU entry or image loading.\n'
    else
        printf 'Probe did not complete successfully. No XNU entry was requested.\n' >&2
    fi
    exit "$result"
}
# Defer signal exit until an in-flight insmod returns and ownership is recorded.
trap 'interrupted=1' HUP INT TERM
trap cleanup EXIT
# Each package holds its own lock before inspecting its sibling. Concurrent
# starts may both refuse; neither can enter while the other holds its lock.
peer="$MODDIR/../$peer_id"
[ ! -L "$peer" ] || fail 'peer module directory is a symlink'
[ ! -e "$peer/.probe-lock" ] && [ ! -L "$peer/.probe-lock" ] || fail 'peer probe locked'
check_signal() { [ "$interrupted" -eq 0 ] || fail 'interrupted'; }
present() {
    [ -e "/sys/module/$1" ] && return 0
    state=$(awk -v name="$1" '$1==name {found=1} END {print found ? "yes" : "no"}' /proc/modules) || state=unknown
    case "$state" in
        no) return 1 ;;
        yes) return 0 ;;
        *) printf 'Probe failed: cannot verify module state for %s\n' "$1" >&2; return 0 ;;
    esac
}
[ -r /proc/modules ] || fail 'cannot read module state'
for marker in update remove; do
    [ ! -e "$MODDIR/$marker" ] && [ ! -L "$MODDIR/$marker" ] || fail "pending module $marker"
done
# Reject extra entries, symlinks and malformed manifests before hashing.
for file in "$MODDIR"/* "$MODDIR"/.[!.]* "$MODDIR"/..?*; do
    [ -e "$file" ] || [ -L "$file" ] || continue
    name=${file##*/}
    case "$name" in
        .probe-lock) continue ;;
        module.prop|action.sh|skip_mount|fki.ko|xnu.ko|target-release|SHA256SUMS) ;;
        *) fail "unexpected module entry: $name" ;;
    esac
    [ -f "$file" ] && [ ! -L "$file" ] || fail "regular file required: $name"
done
[ ! -s skip_mount ] && [ -f skip_mount ] || fail 'empty skip_mount required'
awk '
    BEGIN {n=split("module.prop action.sh skip_mount fki.ko xnu.ko target-release", names, " "); for(i=1;i<=n;i++) allowed[names[i]]=1}
    {if(NF!=2 || length($1)!=64 || $1 ~ /[^0-9a-f]/ || !allowed[$2] || seen[$2]++ || $0!=$1 "  " $2) bad=1}
    END {if(NR!=n) bad=1; exit bad}
' SHA256SUMS || fail 'invalid SHA256SUMS'
sha256sum -c SHA256SUMS || fail 'artifact hash mismatch'
target=$(awk 'NR==1 && /^6[.]6[.][0-9]+-android15-8-[A-Za-z0-9._+-]+$/ {v=$0} END {if(NR==1 && v!="") print v; else exit 1}' target-release) || fail 'invalid target release'
[ "$(uname -r)" = "$target" ] || fail 'target release differs from running kernel'
[ "$(uname -m)" = aarch64 ] || fail 'aarch64 required'
[ "$(getprop ro.product.device)" = piano ] || fail 'product piano required'
[ "$(id -u)" = 0 ] || fail 'root required'
cap=$(awk '$1=="CapEff:" {print $2; exit}' /proc/self/status) || fail 'cannot read capabilities'
case "$cap" in ''|*[!0-9a-fA-F]*) fail 'invalid effective capabilities' ;; esac
digit=$(printf '%s\n' "$cap" | awk '{if(length($0)>=5) print substr($0,length($0)-4,1); else print "0"}')
case "$digit" in 1|3|5|7|9|b|B|d|D|f|F) ;; *) fail 'CAP_SYS_MODULE required' ;; esac
[ "$(awk 'NR==1 {print}' /proc/sys/kernel/modules_disabled)" = 0 ] || fail 'module loading disabled or unknown'
config=$(gzip -dc /proc/config.gz) || fail 'cannot read kernel configuration'
for pair in ARM64:y ARM64_4K_PAGES:y ARM64_PTR_AUTH:y MODULES:y MODVERSIONS:y MODULE_UNLOAD:y MODULE_SIG_FORCE:n; do
    key=CONFIG_${pair%:*}
    expected=${pair#*:}
    printf '%s\n' "$config" | awk -v key="$key" -v expected="$expected" '
        index($0,key "=")==1 {n++; if($0==key "=" expected) good++}
        $0=="# " key " is not set" {n++; if(expected=="n") good++}
        END {exit !(n==1 && good==1)}' || fail "$key=$expected required"
done
# Signing enforcement can also be enabled at runtime independently of config.
if [ -e /sys/module/module/parameters/sig_enforce ] || [ -L /sys/module/module/parameters/sig_enforce ]; then
    signing=$(awk 'NR==1 && ($0=="N" || $0=="0") {good=1} END {if(NR==1 && good) print "off"; else exit 1}' /sys/module/module/parameters/sig_enforce) || fail 'module signing enforcement enabled or unknown'
    [ "$signing" = off ] || fail 'module signing enforcement enabled or unknown'
else
    # ACK signing.c omits sig_enforce and fixes it false with SIG_PROTECT.
    # Otherwise only an explicit SIG=n establishes policy without sysfs.
    printf '%s\n' "$config" | awk '
        /^CONFIG_MODULE_SIG=/ || $0=="# CONFIG_MODULE_SIG is not set" {
            sig++; if($0=="CONFIG_MODULE_SIG=y") sy++; if($0=="CONFIG_MODULE_SIG=n" || $0=="# CONFIG_MODULE_SIG is not set") sn++
        }
        /^CONFIG_MODULE_SIG_PROTECT=/ || $0=="# CONFIG_MODULE_SIG_PROTECT is not set" {
            protect++; if($0=="CONFIG_MODULE_SIG_PROTECT=y") py++
        }
        END {exit !(sig==1 && (sn==1 || (sy==1 && protect==1 && py==1)))}
    ' || fail 'runtime module signing policy unavailable'
fi
awk '/^Features[ \t]*:/ {seen=1; a=0; g=0; for(i=2;i<=NF;i++) {if($i=="paca") a=1; if($i=="pacg") g=1} if(!a || !g) bad=1} END {exit !(seen && !bad)}' /proc/cpuinfo || fail 'CPU PAC required'
# Translate only NUL separators to lines; embedded newlines must not forge
# records. Stage output so a failed tr cannot be hidden by a successful grep.
# Preserve embedded CR as a non-line byte even on awk builds that strip CRLF.
tr '\000\n\r' '\n\001\002' < "$MODDIR/xnu.ko" > "$MODDIR/.probe-lock/xnu.translated" || fail 'cannot inspect xnu parameters'
# A non-NUL-terminated tail must never count as an exact parameter record.
printf '\001\n' >> "$MODDIR/.probe-lock/xnu.translated" || fail 'cannot terminate parameter records'
# Filter the full translated binary before exact validation of the small subset.
# Both no matches and read/write errors refuse loading; never hide pipeline status.
grep -F 'parmtype=' "$MODDIR/.probe-lock/xnu.translated" > "$MODDIR/.probe-lock/xnu.records" || fail 'cannot filter xnu parameters'
awk '/^parmtype=probe_only(:|$)/ {n++; if($0=="parmtype=probe_only:int") good++} END {exit !(n==1 && good==1)}' "$MODDIR/.probe-lock/xnu.records" || fail 'probe_only:int required'
# @EARLY_CHECK@
for name in fki xnu; do
    present "$name" && fail "$name already present; preserving existing modules"
done
check_signal
if insmod "$MODDIR/fki.ko"; then fki_owned=1; else fail 'insmod fki failed'; fi
check_signal
[ -d /sys/module/fki ] && present fki || fail 'fki module state missing'
# Check again immediately before loading xnu; never adopt a preexisting module.
present xnu && fail 'xnu appeared before insertion; preserving it'
if insmod "$MODDIR/xnu.ko" probe_only=1; then xnu_owned=1; else fail 'insmod xnu probe_only=1 failed'; fi
check_signal
[ -d /sys/module/xnu ] && present xnu || fail 'xnu module state missing'
[ "$(awk 'NR==1 {print}' /sys/module/xnu/parameters/probe_only)" = 1 ] || fail 'xnu probe_only=1 not observable'
check_signal
# @EARLY_RUN@
exit 0
