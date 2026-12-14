/* SPDX-License-Identifier: APSL-2.0 */
/* Local source-built LINUX64 bare Mach-O; never installed as firmware. */
.section .rodata.xnu_early,"a",%progbits
.balign 8
.global xnu_early_start
.global xnu_early_end
.type xnu_early_start, %object
xnu_early_start:
.incbin XNU_EARLY_IMAGE_PATH
xnu_early_end:
.size xnu_early_start, xnu_early_end - xnu_early_start
.section .note.GNU-stack,"",%progbits
