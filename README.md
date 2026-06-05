# Ghostscript PDF Compression Service using Podman

A container-native PDF compression service using Ghostscript.  
It runs under rootless Podman with nested namespaces to isolate the execution environment.

---

## Security and Isolation Architecture

- **Rootless-in-Rootless Execution:** The parent API container runs as an unprivileged user on the host. The child Ghostscript containers run nested inside the parent using Podman's native user namespaces, limiting the scope of any potential container breakout.
- **In-Memory Temporary Storage:** The service utilizes local Linux `tmpfs` mounts for temporary workspaces, active job folders, and the inner container’s execution write states, keeping transient job files in RAM.
- **Worker Container Restrictions:** The dynamically spawned child container runs with `--cap-drop=ALL`, `--security-opt=no-new-privileges`, `--network none`, `--read-only`, and handles the OCI `mqueue` mounting restriction using `/dev/null` redirection.

---

## Prerequisites

- Host operating system: Linux (or macOS/Windows utilizing a Podman Machine virtual environment).
- Podman and Podman Compose installed.
- Rootless system socket activated:
  ```bash
  systemctl --user enable --now podman.socket
- Build using `build.sh` script.

---

## License

This project is open-source software licensed under the [Apache License, Version 2.0](https://opensource.org/license/apache-2-0).
