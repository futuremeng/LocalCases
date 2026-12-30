#!/usr/bin/env bash
# Install Rust (rustup + stable) from the rsproxy.cn mirror and point cargo at
# the rsproxy crates.io mirror. Everything lives under $RUST_ROOT so the small
# root filesystem is not filled up.
set -euo pipefail

RUST_ROOT=${RUST_ROOT:-/mnt/data/rust}
export RUSTUP_HOME="$RUST_ROOT/rustup"
export CARGO_HOME="$RUST_ROOT/cargo"
export RUSTUP_DIST_SERVER=https://rsproxy.cn
export RUSTUP_UPDATE_ROOT=https://rsproxy.cn/rustup

mkdir -p "$RUSTUP_HOME" "$CARGO_HOME"

if [ ! -x "$CARGO_HOME/bin/cargo" ]; then
    if [ ! -f /tmp/rustup-init.sh ]; then
        curl --proto '=https' --tlsv1.2 -sSf -o /tmp/rustup-init.sh \
            https://rsproxy.cn/rustup-init.sh
    fi
    sh /tmp/rustup-init.sh -y --profile minimal --default-toolchain stable
fi

# crates.io is reachable from this network (index.crates.io / static.crates.io
# both return 200), so only fall back to the rsproxy mirror when it is not.
# Measured here: rsproxy's sparse index is missing packages (e.g. `askama` ->
# 404), so it must not be used unconditionally.
if curl -s -o /dev/null --max-time 20 https://index.crates.io/as/ka/askama; then
    rm -f "$CARGO_HOME/config.toml"
    echo 'crates.io reachable -> using the default registry'
else
    cat > "$CARGO_HOME/config.toml" <<'CFG'
[source.crates-io]
replace-with = 'rsproxy-sparse'

[source.rsproxy]
registry = "https://rsproxy.cn/crates.io-index"

[source.rsproxy-sparse]
registry = "sparse+https://rsproxy.cn/crates.io-index/"

[registries.rsproxy]
index = "https://rsproxy.cn/crates.io-index"

[net]
git-fetch-with-cli = true
CFG
    echo 'crates.io unreachable -> using rsproxy.cn mirror'
fi

# shellcheck disable=SC2016
echo 'add to PATH:  export RUSTUP_HOME=/mnt/data/rust/rustup CARGO_HOME=/mnt/data/rust/cargo PATH="$CARGO_HOME/bin:$PATH"'
"$CARGO_HOME/bin/rustc" --version
"$CARGO_HOME/bin/cargo" --version
