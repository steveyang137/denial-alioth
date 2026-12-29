#!/usr/bin/env bash
# Run after desktop-signal-v0712/apply.sh inside the private Denial tree.
set -euo pipefail
src=$(dirname -- "$0")
target=plugins/denial_desktop/lib/src/widgets/shade
[[ -f "$target/x55_status.dart" && ! -L "$target/x55_status.dart" ]]
[[ ! -e "$target/x55_live.dart" && ! -L "$target/x55_live.dart" ]]
echo "02457e2ec299f6d1602848860c485e50d8fe3c04c87e3d1d3218e64d58ef6a65  $src/x55_live.dart" | sha256sum --check
echo "47e222e8e5dc5a0591a61959c4950f25ef91118db4db855c50692092c61cf76f  $target/x55_status.dart" | sha256sum --check
echo "73355308f65b3e9c3abe08377339d844a1bcd1b37b6f1bb2425e460b4e786d9e  $src/0011-x55-live.patch" | sha256sum --check
patch --batch --forward --fuzz=0 -p1 < "$src/0011-x55-live.patch"
install -m 644 "$src/x55_live.dart" "$target/x55_live.dart"
echo "e45fab6ffe0968af76c6827051d6ed3743dab9396b9ab52d43e28ebce2224ca8  $target/x55_status.dart" | sha256sum --check
