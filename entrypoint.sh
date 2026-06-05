#!/bin/bash
set -e

TAR_FILE="/var/tmp/ghostscript.tar"
HASH_STORE="/var/lib/containers/storage/ghostscript.sha256"

# Ensure the parent storage directory exists on the persistent volume
mkdir -p "$(dirname "$HASH_STORE")"

if [ -f "$TAR_FILE" ]; then
  # 1. Compute the SHA256 of the currently bundled tar file
  echo "Calculating SHA256 checksum of the bundled worker archive..."
  CURRENT_HASH=$(sha256sum "$TAR_FILE" | awk '{print $1}')

  # 2. Retrieve the cached hash if it exists
  CACHED_HASH=""
  if [ -f "$HASH_STORE" ]; then
    CACHED_HASH=$(cat "$HASH_STORE")
  fi

  # 3. Verify that the image exists in the local namespace AND matches the hash
  if podman image exists ghostscript-hardened:latest && [ "$CURRENT_HASH" = "$CACHED_HASH" ]; then
    echo "Ghostscript worker is already cached and matches the latest version. Skipping load."
  else
    echo "A new or missing worker image version detected. Updating Ghostscript worker..."
    podman load -i "$TAR_FILE"

    # Save the new hash to the persistent volume upon successful load
    echo "$CURRENT_HASH" > "$HASH_STORE"
    echo "Worker cache updated successfully."
  fi
else
  echo "Warning: Bundled worker archive not found at $TAR_FILE."
fi

# Set a fallback default if UVICORN_WORKERS is empty or unset
UVICORN_WORKERS=${UVICORN_WORKERS:-1}

echo "Starting FastAPI Application with $UVICORN_WORKERS worker(s)..."
exec uvicorn app:app --host 0.0.0.0 --port 8000 --workers "$UVICORN_WORKERS"
