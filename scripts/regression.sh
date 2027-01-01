#!/bin/sh
# Run from a locked build with the pinned Rust checkout in .local/ownfoil-rs.
set -eu
cd "$(dirname "$0")/.."
test -x ./ownfoil
test -x .local/ownfoil-rs/target/debug/ownfoil-rs
# Keep the server suites sequential because several share the discovery port.
for suite in smoke accounts throttle administration browser management organize cancellation uploads \
    realtime events legacy reconcile discovery transfers differential admin_differential \
    graphql enrichment media scheduler titledb graph_pages graph_differential upgrade backup; do
    echo "Running $suite"
    python3 "tests/$suite.py"
done
python3 tests/formats.py --rust
node tests/shop.mjs
