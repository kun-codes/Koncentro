#!/bin/bash
set -euo pipefail

repo_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root/app-rummage-wrapper-src"
target_dir="${CARGO_TARGET_DIR:-$PWD/target}"
if [[ "$target_dir" != /* ]]; then
    target_dir="$PWD/$target_dir"
fi

target="${TARGET:-$(uname -m)-unknown-linux-musl}"

rustup target add "$target"
lld="$(find "$(rustc --print sysroot)/lib/rustlib" -type f -path '*/bin/rust-lld' -print -quit)"
[[ -n "$lld" ]]

linker_var="CARGO_TARGET_${target^^}_LINKER"
linker_var="${linker_var//-/_}"
env "$linker_var=$lld" cargo build --release --locked --target "$target"

install -m 755 "$target_dir/$target/release/app-rummage-wrapper" "$repo_root/app-rummage-wrapper"
