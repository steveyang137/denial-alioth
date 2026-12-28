#!/usr/bin/env bash
# Run via scripts/in-build-root.sh unshare --net. Only touch a dedicated test build.
set -euo pipefail
cd "$(dirname "$0")/../.."
label=${1:-}
jobs=${JOBS:-6}
[[ $label =~ ^x55-v1-[ab]$ && $jobs =~ ^([1-9]|1[0-2])$ && $PWD != *' '* ]] || exit 2
export ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- RUSTUP_TOOLCHAIN=1.98.0
export LC_ALL=C TZ=UTC PYTHONHASHSEED=0 SOURCE_DATE_EPOCH=1787961600
export KBUILD_BUILD_TIMESTAMP="Sat Aug 29 00:00:00 UTC 2026"
export KBUILD_BUILD_USER=local KBUILD_BUILD_HOST=alioth-review KBUILD_BUILD_VERSION=1 LOCALVERSION=
b="$PWD/build/alioth-kernel-$label"
base=out/alioth-kernel-power4
patchfile=kernel/optional/alioth-cellular.patch
dt=arch/arm64/boot/dts/qcom/sm8250-xiaomi-alioth
sha256sum --check --strict <<EOF
5d002fdacfc9875f66818f8adaf608f643ce5c031be6313a31c70fda7e39d306  $base/inputs.sha256
72c569cda9b0da4796e208f4d91d1728ba318f6e2814983823f732788d2f4ed0  $base/output.sha256
190d52365f6c685a1377a58d2a406d9221bf2920b74b0e5a4f8894818e885dc5  $patchfile
EOF
sha256sum --check --strict "$base/inputs.sha256"
if [[ ! -e $b ]]; then
    bash scripts/build-alioth-kernel.sh "$label"
fi
[[ $(realpath "$b") == "$b" && $(realpath "$b/src") == "$b/src" && $(realpath "$b/obj") == "$b/obj" ]]
cmp "$b/inputs.sha256" "$base/inputs.sha256"
cmp "$b/output.sha256" "$base/output.sha256"
(cd "$b/obj" && sha256sum --check --strict ../output.sha256)
mkdir "$b/pcie"
cat "$base/inputs.sha256" > "$b/pcie/inputs.sha256"
sha256sum "$patchfile" cellular/pcie/{build.sh,link.patch,enumerate.patch} >> "$b/pcie/inputs.sha256"
# Reuse only the board wiring. Do not include the guard4 Kconfig or MHI changes.
awk -v path="a/$dt.dts" '/^diff --git / { copy = ($3 == path) } copy' "$patchfile" > "$b/pcie/board.patch"
patch -d "$b/src" -p1 --batch --forward --fuzz=0 < "$b/pcie/board.patch"
echo "7dcd8320560376fab29dd403d252488c4d47802136df25c131ba07758ab580d8  $b/src/$dt.dts" | sha256sum -c -
for change in link enumerate; do
    patch -d "$b/src" -p1 --batch --forward --fuzz=0 < "cellular/pcie/$change.patch"
done
export KCFLAGS="-fdebug-prefix-map=$b=/usr/src/alioth -fmacro-prefix-map=$b=/usr/src/alioth"
export KAFLAGS="-fdebug-prefix-map=$b=/usr/src/alioth"
make -C "$b/src" O="$b/obj" -j"$jobs" DTC_FLAGS=-@ Image.gz qcom/sm8250-xiaomi-alioth.dtb
make -C "$b/src" O="$b/obj" -j"$jobs" W=1 drivers/input/touchscreen/ft8756.ko \
     drivers/power/supply/qcom_fg.ko
sha256sum --check --strict "$b/pcie/inputs.sha256"
(
    cd "$b/obj"
    grep -E '  (\.config|drivers/.*\.ko)$' ../output.sha256 | sha256sum --check --strict -
    echo '9c14182242b867f099b47f97090620d3d228bd15e9a67f4c35e4025c98857951  vmlinux.symvers' | sha256sum -c -
    sha256sum .config arch/arm64/boot/Image.gz "$dt.dtb" drivers/pci/pcie/aspm.o \
        vmlinux vmlinux.symvers Module.symvers drivers/input/touchscreen/ft8756.ko \
        drivers/power/supply/qcom_fg.ko > ../pcie/output.sha256
)
cat "$b/pcie/output.sha256"
