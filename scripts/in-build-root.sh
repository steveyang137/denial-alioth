#!/usr/bin/env bash
set -euo pipefail
task_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
task_chroot="$task_root/build/host-root"
exec unshare --user --map-root-user --mount --pid --fork --propagation private \
    bash -c '
        set -euo pipefail
        task_chroot="$1"
        task_root="$2"
        shift 2
        mount --bind "$task_root" "$task_chroot/work"
        mount --rbind /dev "$task_chroot/dev"
        mount --make-rslave "$task_chroot/dev"
        mount -t proc proc "$task_chroot/proc"
        exec chroot "$task_chroot" /usr/bin/env \
            XDG_CACHE_HOME=/work/build/cache \
            CARGO_HOME=/work/build/cargo \
            RUSTUP_HOME=/work/build/rustup \
            PUB_CACHE=/work/build/pub-cache \
            TAR_OPTIONS=--no-same-owner \
            DENIAL_PC_DEPENDENCY_ROOT=/work/build/dependencies \
            DENIAL_PC_BUILD_ROOT=/work/build/host-output \
            DENIAL_FLUTTER_ENGINE_CACHE_ROOT=/work/build/flutter-engine \
            DENIAL_FLUTTER_ENGINE_JOBS=4 \
            DENIAL_BUILD_JOBS=4 \
            PATH=/work/build/cargo/bin:/usr/local/sbin:/usr/local/bin:/usr/bin \
            /usr/bin/bash -c '\''cd /work; exec "$@"'\'' bash "$@"
    ' bash "$task_chroot" "$task_root" "$@"
