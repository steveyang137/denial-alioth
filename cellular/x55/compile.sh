#!/usr/bin/env bash
# Only used in the offline sandbox. The source and reference kernel are read-only.
set -euo pipefail
[[ $PWD =~ ^/work/build/alioth-kernel-x55-v1-[ab]$ && -f /stage/ext/Kbuild ]]
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- LOCALVERSION=
export TZ=UTC PYTHONHASHSEED=0 SOURCE_DATE_EPOCH=1787961600
export KBUILD_BUILD_USER=local KBUILD_BUILD_HOST=alioth-review KBUILD_BUILD_VERSION=1
export KBUILD_BUILD_TIMESTAMP="Sat Aug 29 00:00:00 UTC 2026"
export KCFLAGS="-fdebug-prefix-map=$PWD=/usr/src/alioth -fmacro-prefix-map=$PWD=/usr/src/alioth"
export KAFLAGS="-fdebug-prefix-map=$PWD=/usr/src/alioth"
test "$(aarch64-linux-gnu-gcc -dumpfullversion)" = 16.2.0
aarch64-linux-gnu-ld -v | grep -E ' 2\.47$'

# Grow the private symbol table with these exact in-tree dependencies.
make -s -C "$PWD/src" O="$PWD/obj" -j2 W=1 \
    drivers/bus/mhi/host/mhi.ko net/qrtr/qrtr.ko net/qrtr/qrtr-mhi.ko
make -s -C "$PWD/obj" M=/stage/ext -j2 W=1 KCFLAGS="$KCFLAGS -Werror" modules
for m in /stage/ext/*.ko; do
    aarch64-linux-gnu-nm -u "$m" > "$m.imports"
done
