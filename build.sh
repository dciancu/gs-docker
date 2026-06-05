#!/bin/bash
set -e

echo "1. Building local Ghostscript Worker..."
podman build -t ghostscript-hardened:latest -f Dockerfile.worker .

echo "2. Saving Worker to offline tarball..."
podman save ghostscript-hardened:latest -o ghostscript.tar

echo "3. Packaging local API with pre-loaded worker..."
podman build -t pdf-compressor-api:latest -f Dockerfile.api .

echo "4. Cleaning up build artifacts..."
rm -f ghostscript.tar

echo "Build complete."
