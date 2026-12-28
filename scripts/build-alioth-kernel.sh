#!/usr/bin/env bash
# Within scripts/in-build-root.sh. Never connects to or installs on a phone.
set -euo pipefail
cd "$(dirname "$0")/.."
root=$PWD
label=${1:-review}
jobs=${JOBS:-8}
if [[ ! $label =~ ^[a-z0-9][a-z0-9_-]*$ || ! $jobs =~ ^([1-9]|1[0-2])$ || $root == *' '* ]]; then
    echo "Use the build root, a simple build name, and JOBS from 1 to 12" >&2
    exit 2
fi

commit=71f4068cb254730bcf334cde9bdd6ca183e4fcd0
archive=downloads/linux-$commit.tar.gz
base_patch=metadata/installation/alioth-kernel-device.patch
config=kernel/config/alioth-binderfs.config
sha256sum --check <<EOF
126b270f42011871e375a9e7bba09f9346ea182573101b5346fbc3140f3be108  $archive
51a190487837cf59850720058e1ae3986256ef6197e758b8e31a162da8fc6311  $base_patch
d94e468318815784b0e162681b29801305fc012a4466c6c44b83969040f7a8e6  $config
EOF

export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- RUSTUP_TOOLCHAIN=1.98.0
# gen_header.py iterates over a set of Adreno variants.
export LC_ALL=C TZ=UTC PYTHONHASHSEED=0 SOURCE_DATE_EPOCH=1787961600
export KBUILD_BUILD_TIMESTAMP="Sat Aug 29 00:00:00 UTC 2026"
export KBUILD_BUILD_USER=local KBUILD_BUILD_HOST=alioth-review KBUILD_BUILD_VERSION=1
export LOCALVERSION=
build=$root/build/alioth-kernel-$label
src=$build/src
obj=$build/obj
# A clean object tree also avoids accidentally picking up the installed build.
mkdir "$build"
mkdir "$src" "$obj"
tar --extract --gzip --no-same-owner --strip-components=1 -f "$archive" -C "$src"
shopt -s nullglob
fragments=(kernel/config/*.fragment)
patches=()
patch -d "$src" -p1 --batch --fuzz=0 --forward < "$base_patch"
while read -r name; do
    [[ "$name" =~ ^[0-9]{4}-[a-z0-9.-]+\.patch$ ]] || exit 2
    patches+=("kernel/patches/$name")
    patch -d "$src" -p1 --batch --fuzz=0 --forward < "kernel/patches/$name"
done <kernel/series
sha256sum "$archive" "$base_patch" "$config" "${fragments[@]}" kernel/series \
    "${patches[@]}" scripts/build-alioth-kernel.sh > "$build/inputs.sha256"

test "$(aarch64-linux-gnu-gcc -dumpfullversion)" = 16.2.0
aarch64-linux-gnu-ld -v | grep -E ' 2\.47$'
export KCFLAGS="-fdebug-prefix-map=$build=/usr/src/alioth -fmacro-prefix-map=$build=/usr/src/alioth"
export KAFLAGS="-fdebug-prefix-map=$build=/usr/src/alioth"
if (( ${#fragments[@]} )); then
    "$src/scripts/kconfig/merge_config.sh" -m -O "$obj" "$config" "${fragments[@]}"
else
    cp "$config" "$obj/.config"
fi
cp "$obj/.config" "$build/expected.config"
make -C "$src" O="$obj" olddefconfig
"$src/scripts/diffconfig" "$build/expected.config" "$obj/.config" > "$build/config-drift"
if [[ -s "$build/config-drift" ]]; then
    cat "$build/config-drift" >&2
    echo "Unexpected changes after olddefconfig" >&2
    exit 1
fi
make -C "$src" O="$obj" -j"$jobs" DTC_FLAGS=-@ Image.gz qcom/sm8250-xiaomi-alioth.dtb
test "$(cat "$obj/include/config/kernel.release")" = 7.2.0
# Build only the two changed modules, against the very same vmlinux.
make -C "$src" O="$obj" -j"$jobs" W=1 drivers/input/touchscreen/ft8756.ko \
    drivers/power/supply/qcom_fg.ko
(
    cd "$obj"
    sha256sum .config arch/arm64/boot/Image.gz \
        arch/arm64/boot/dts/qcom/sm8250-xiaomi-alioth.dtb \
        drivers/input/touchscreen/ft8756.ko drivers/power/supply/qcom_fg.ko \
        > "$build/output.sha256"
)
cat "$build/output.sha256"
