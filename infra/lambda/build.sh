#!/usr/bin/env bash
# Build the Lambda deployment zip for the python3.11 runtime on arm64 (Graviton).
#
# The connector has native code (cryptography, cffi, nanoarrow), so wheels for macOS would
# fail on Lambda. uv cross-installs Linux wheels instead: --python-platform picks the
# manylinux2014 (glibc 2.17) builds that run on Amazon Linux 2, and --only-binary refuses
# anything that would need compiling here. No Docker needed.
#
# Output: infra/lambda/dist/registry-pulse-s3-loader.zip  (build/ and dist/ are gitignored)
set -euo pipefail
cd "$(dirname "$0")"
UV="${UV:-$HOME/.local/bin/uv}"

rm -rf build dist
mkdir -p build dist
"$UV" pip install --quiet \
  --target build \
  --python-platform aarch64-manylinux2014 \
  --python-version 3.11 \
  --only-binary :all: \
  -r requirements.txt
cp handler.py build/
(cd build && zip -qr9 ../dist/registry-pulse-s3-loader.zip . -x '*__pycache__*')
ls -lh dist/registry-pulse-s3-loader.zip
