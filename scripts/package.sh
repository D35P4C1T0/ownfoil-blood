#!/bin/sh
# Package the locally built server using a fixed allowlist. Do not copy state.
set -eu
cd "$(dirname "$0")/.."
test "$(uname -s)-$(uname -m)" = Linux-x86_64
test -x ./ownfoil
mkdir -p dist
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
name=ownfoil-blood-linux-amd64
mkdir "$stage/$name"
install -m 0755 ownfoil "$stage/$name/"
install -m 0644 LICENSE README.md IMPLEMENTATION.md Dockerfile compose.yaml .dockerignore "$stage/$name/"
mkdir "$stage/$name/docs"
install -m 0644 docs/backup.md docs/release.md docs/scans.md docs/responses.md docs/delivery.md "$stage/$name/docs/"
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner --mode='u+rwX,go+rX,go-w' \
    -C "$stage" -cf "$stage/package.tar" "$name"
gzip -n -c "$stage/package.tar" > "$stage/$name.tar.gz"
mv "$stage/$name.tar.gz" dist/
cd dist
sha256sum "$name.tar.gz" > "$name.tar.gz.sha256"
sha256sum -c "$name.tar.gz.sha256"
