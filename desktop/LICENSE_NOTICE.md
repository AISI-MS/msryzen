# MSRyzen Desktop Third-Party License & Compliance Notice

This document records licensing obligations for the bundled local-deployment MSRyzen Desktop distribution.

## 1. LangGraph Runtime Components

- **`langgraph-cli`**: **MIT License**.
- **`langgraph-api` / `langgraph-api-core-bin`**: **Elastic License 2.0 (ELv2)** (used to run the local Agent Server via `python -m langgraph_cli dev --no-reload`).
- **Deployment Scope**:
  - MSRyzen is distributed strictly for local desktop / self-hosted single-user execution and is **not** offered as a hosted or managed online service.
  - All copyright, trademark, and license notices must remain intact; circumvention of license-key or feature-gating mechanisms is prohibited.

## 2. Other Bundled Runtime Components

- **Electron & Chromium**: MIT / BSD-style open-source licenses (shipped alongside Chromium's `LICENSES.chromium.html` in the Electron output directory).
- **Standalone Python Runtime (`python-build-standalone`)**: PSF License Version 2 and underlying third-party C library licenses included with the runtime distribution.
- **Portable Git / Git Bash (staged under `payload/runtime/git`)**: GNU General Public License v2 (GPLv2) for Git and included MSYS2/GNU utilities; corresponding copyright notices and source-availability obligations apply when redistributing the bundled runtime.
