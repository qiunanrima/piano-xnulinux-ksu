# SPDX-License-Identifier: GPL-2.0-only
# Kleaf invokes this wrapper with KERNEL_SRC, M (relative to the kernel), and O.
# Direct Ubuntu builds may instead set KDIR; existing per-module builds still work.
KDIR ?= /lib/modules/$(shell uname -r)/build
KERNEL_SRC ?= $(KDIR)
M ?= $(CURDIR)

.PHONY: all modules modules_install clean
all: modules
modules modules_install clean:
	+$(MAKE) -C "$(KERNEL_SRC)" M="$(M)" $(if $(O),O="$(O)") $@
