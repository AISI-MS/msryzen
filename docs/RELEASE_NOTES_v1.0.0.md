# MSRyzen 1.0.0

Local-first proteomics agent workbench built on Deep Agents and LangGraph. Runs entirely on your own Windows 11 desktop or Linux workstation/server with no hosted backend.

## Highlights

- **Multi-workflow Proteomics Agent**: Supports bottom-up DDA/DIA, top-down (TopPIC Suite / Informed-Proteomics / FLASHDeconv), FragPipe templates, ProteoWizard `msconvert`, interactive lineage graph, and MCP visualization servers.
- **Parameter Search & PTM Dictionary**: Guided parameter optimization with isotope-zone physics guard, zero-hit parsimony, symmetric Occam refinement, and offline Unimod per-residue PTM lookup.
- **First-Run Onboarding & Tool Management**: 3-step setup wizard (Model → Workspace → Tools), one-click pinned SHA-256 open-source tool install (`sage`) with live progress, local folder registration with read-only file previews, version detection, and approval-gated `plugin-integrator` for integrating additional CLI tools.
- **Fast Windows Portable Package**: Single-archive verified payload (`payload.zip` + `payload.sha256`) cuts Windows Explorer extraction to ~6 seconds and auto-unpacks in ~3 seconds on first launch via native `tar.exe`.

## Downloads

| Platform | Asset | Notes |
| --- | --- | --- |
| Windows 11 (x64) | `MSRyzen-1.0.0-win-x64.zip` | Portable desktop app with bundled Python 3.12 & Portable Git Bash |
| Linux (x64) | `MSRyzen-1.0.0-linux-x64.tar.gz` | Prebuilt static UI (`ui/out/`) + one-step Python 3.12+ setup (no Node.js needed) |
| Checksums | `SHA256SUMS.txt` | Verify integrity via `sha256sum -c SHA256SUMS.txt` / `Get-FileHash` |

## Quick Start

### Windows 11
1. Extract `MSRyzen-1.0.0-win-x64.zip` to a writable directory (e.g., `D:\MSRyzen\`).
2. Double-click `MSRyzen.exe` (first launch auto-prepares the bundled runtime in a few seconds).
3. Complete the 3-step onboarding wizard: enter your OpenAI-compatible Model API credentials, add a workspace folder, and install or register local mass spectrometry tools.

### Linux
1. Extract and initialize the Python 3.12+ environment:
   ```bash
   tar -xzf MSRyzen-1.0.0-linux-x64.tar.gz
   cd MSRyzen-1.0.0-linux-x64
   ./install-linux.sh
   ```
2. Launch the single-process workbench (API + static UI on one port):
   ```bash
   MSRYZEN_HOST=0.0.0.0 MSRYZEN_PORT=18980 ./start-prod.sh
   ```
3. Open `http://127.0.0.1:18980` (or your forwarded server port) and finish the 3-step setup wizard.

## Known Notes

- **Windows SmartScreen**: Unsigned desktop builds may show a one-time SmartScreen prompt on first launch; verify the archive against `SHA256SUMS.txt` before running.
- **External MS Tools**: Proprietary or installer-only tools (`DIA-NN`, `FragPipe`, `msconvert`, `TopPIC`, etc.) are not bundled; use **Settings → Tools** for official download links and local path registration (see `INSTALL_GUIDE.md`).
