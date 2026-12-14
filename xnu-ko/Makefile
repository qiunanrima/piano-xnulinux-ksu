# SPDX-License-Identifier: APSL-2.0
# xnu.ko: the APSL side. Out-of-tree, non-GPL module that only uses fki.h.
obj-m += xnu.o
xnu-y := xnu_main.o macho.o adt.o world.o
ccflags-y += -Wno-declaration-after-statement
# the compiler's atomics (the host's events, or'ed into XNU's memory) as instructions here: the calls GCC makes of them
# by default (__aarch64_ldset4_rel and its like) are libgcc's, which a module is not linked with
ccflags-y += $(call cc-option,-mno-outline-atomics)

ifneq ($(origin XNU_EARLY_IMAGE),undefined)
# Validate the literal value before using it in a shell command or assembler argument.
xnu_early_path := $(value XNU_EARLY_IMAGE)
ifneq (x$(xnu_early_path),x$(strip $(xnu_early_path)))
$(error XNU_EARLY_IMAGE must not contain whitespace)
endif
xnu_early_chars := a b c d e f g h i j k l m n o p q r s t u v w x y z A B C D E F G H I J K L M N O P Q R S T U V W X Y Z 0 1 2 3 4 5 6 7 8 9 / . _ -
xnu_early_strip = $(if $(2),$(call xnu_early_strip,$(subst $(firstword $(2)),,$(1)),$(wordlist 2,$(words $(2)),$(2))),$(1))
ifneq ($(words $(xnu_early_path)),1)
$(error XNU_EARLY_IMAGE must be one absolute path)
endif
ifneq ($(call xnu_early_strip,$(xnu_early_path),$(xnu_early_chars)),)
$(error XNU_EARLY_IMAGE accepts only ASCII letters, digits, / . _ and -)
endif
ifeq ($(filter /%,$(xnu_early_path)),)
$(error XNU_EARLY_IMAGE must be an absolute path)
endif
ifneq ($(shell test -f '$(xnu_early_path)' && test -r '$(xnu_early_path)' && echo yes),yes)
$(error XNU_EARLY_IMAGE must be an existing readable regular file)
endif
ifneq ($(CONFIG_ARM64):$(CONFIG_MODULE_SIG_PROTECT):$(VERSION).$(PATCHLEVEL),y:y:6.6)
$(error XNU_EARLY_IMAGE requires ARM64 Linux 6.6 with CONFIG_MODULE_SIG_PROTECT=y)
endif
xnu-y += early_image.o
ccflags-y += -DXNU_EARLY_IMAGE=1
AFLAGS_early_image.o += -DXNU_EARLY_IMAGE_PATH=\"$(xnu_early_path)\"
# Kbuild tracks the command (including the path); also track changes to the image itself.
$(obj)/early_image.o: $(xnu_early_path)
endif
