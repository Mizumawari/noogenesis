#!/usr/bin/env bash
# Build release binaries of the Go kit into dist/ with checksums.
#   scripts/build-release.sh v0.1.0
set -euo pipefail
ver="${1:?version}"
here="$(cd "$(dirname "$0")/.." && pwd)"
out="$here/dist"
rm -rf "$out"; mkdir -p "$out"
for target in linux/amd64 linux/arm64 darwin/arm64 darwin/amd64; do
  os="${target%/*}"; arch="${target#*/}"
  name="noogenesis-devices-$ver-$os-$arch"
  mkdir -p "$out/$name"
  for cmd in devrun devoutbox devbench; do
    (cd "$here/devices/go" && CGO_ENABLED=0 GOOS=$os GOARCH=$arch \
      go build -trimpath -ldflags "-s -w" -o "$out/$name/$cmd" "./cmd/$cmd")
  done
  cp "$here/LICENSE" "$here/devices/go/README.md" "$out/$name/"
  cp -r "$here/examples/hosts" "$out/$name/examples"
  cp "$here/scripts/selftest.sh" "$out/$name/"
  tar -C "$out" -czf "$out/$name.tar.gz" "$name"
  rm -rf "$out/$name"
done
(cd "$out" && sha256sum *.tar.gz > SHA256SUMS)
ls -l "$out"
