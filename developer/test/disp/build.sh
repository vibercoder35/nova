#!/bin/sh
# Build the two emulator images for emu_disp.py with the exact NOVA compiler flags:
#   new.bin = this tree's src/disp.c + src/hud.c (night 4), old.bin = tmp/night4/base/src/hud.c (before night 4).
set -e; cd "$(dirname "$0")"; SDK=${SDK:-../../sdk}; OLD=${OLD:-../../../tmp/night4/base/mod/src}
T=$(mktemp -d -p .)
CF="--target=armv7a-none-eabi -mthumb -mcpu=cortex-a7 -mfloat-abi=soft -O3 -ffreestanding -fno-builtin -nostdlib -fno-unwind-tables -fno-asynchronous-unwind-tables -fno-pic -mno-unaligned-access -ffunction-sections -fdata-sections -I$SDK -Wall -Wno-misleading-indentation -Wno-parentheses -Wno-unused-function"
printf 'ENTRY(test_entry)\nSECTIONS { . = 0x880000; .text : { *(.text.entry) *(.text*) *(.rodata*) } .data : { *(.data*) } .bss : { __bss_start = .; *(.bss*) *(COMMON) __bss_end = .; } }\n' > $T/t.ld
clang $CF -I../../src -c ../../src/disp.c -o $T/disp.o; clang $CF -I../../src -c ../../src/hud.c -o $T/hud.o; clang $CF -I../../src -I. -c stub_new.c -o $T/sn.o
ld.lld -T $T/t.ld $T/disp.o $T/hud.o $T/sn.o -o new.elf
clang $CF -I$OLD -c $OLD/hud.c -o $T/hudo.o; clang $CF -I$OLD -I. -c stub_old.c -o $T/so.o
ld.lld -T $T/t.ld $T/hudo.o $T/so.o -o old.elf
for n in new old; do
  llvm-objcopy -O binary $n.elf $n.bin
  if ! llvm-nm $n.elf > $T/$n.sym; then echo "llvm-nm failed in $n"; rm -rf $T; exit 1; fi
  sort $T/$n.sym > $n.sym
  if ! llvm-nm -u $n.elf > $T/$n.undef; then echo "llvm-nm failed in $n"; rm -rf $T; exit 1; fi
  if [ -s $T/$n.undef ]; then echo "UNDEFINED in $n"; cat $T/$n.undef; rm -rf $T; exit 1; fi
done
rm -rf $T; ls -l new.bin old.bin | awk '{print $9, $5, "bytes"}'
