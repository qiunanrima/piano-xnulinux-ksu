# Piano XNU TU compile-only branch
This branch tests the real Apple xnu-12377.121.6 source file
osfmk/arm64/arm_vm_init.c, including candidate guest patch 0024.
source-tu-compat.patch preserves the relevant source contexts from
Droid-VM/macOS-DroidVM 524d27bf57ae92375aa39e3a81e11727c08973ff and
the already published Piano branch baseline 526a101e. The separate
AMFI page-size compatibility addition and BTI guarded-page exception
are not used. Original Apple notices and license apply to Apple code;
consult the upstream repositories for their patch licenses.
The ordinary VMAPPLE DEVELOPMENT configuration is only a compilation
probe. It is not the full BCM2837/Piano kernel build, a module,
a flashable image, or a boot result. No Apple SDK or image is uploaded.
