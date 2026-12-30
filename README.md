# MSRyzen

**An Agentic Platform for Unified Proteomics Analysis and Evidence-Centric Visualization**

[![Preprint](https://img.shields.io/badge/ChemRxiv-10.26434%2Fchemrxiv.15012582%2Fv1-0d9488)](https://doi.org/10.26434/chemrxiv.15012582/v1)
[![Live Demo](https://img.shields.io/badge/Live%20Demo-msryzen.aisi--mz.xyz-16a34a)](https://msryzen.aisi-mz.xyz)
[![Viewer Demo](https://img.shields.io/badge/Viewer%20Demo-msryzen--viewer.aisi--mz.xyz-7c3aed)](https://msryzen-viewer.aisi-mz.xyz)
[![Release](https://img.shields.io/badge/Release-v1.0.0-2563eb)](https://github.com/AISI-MS/msryzen/releases)
[![Proteo-Viewer](https://img.shields.io/badge/Repo-Proteo--Viewer-64748b)](https://github.com/AISI-MS/proteo-viewer)
[![Python](https://img.shields.io/badge/Python-3.12%2B-3776ab)](#linux-workstation--server)

MSRyzen is a local-first proteomics agent workbench built on Deep Agents and LangGraph. Describe your experimental goal in natural language, and MSRyzen plans multi-tool mass spectrometry workflows (bottom-up DDA/DIA and top-down), iteratively optimizes search parameters against quantitative metrics and holdout controls, and links identification summaries directly to reproducible run provenance and interactive spectral visualization.

> **Online Demo:** Try **[MSRyzen Workbench](https://msryzen.aisi-mz.xyz)** and **[Proteo-Viewer Visualization Hub](https://msryzen-viewer.aisi-mz.xyz)** directly in your browser (for private or large-scale MS datasets, use local deployment below).
>
> **Paper:** Yucheng Liao, Jubao Cheng, Zexu Xiao, Tao Yi, Jiaxiang Ding, Weijie Zhang. *MSRyzen: An Agentic Platform for Unified Proteomics Analysis and Evidence-Centric Visualization.* ChemRxiv (2026). [https://doi.org/10.26434/chemrxiv.15012582/v1](https://doi.org/10.26434/chemrxiv.15012582/v1)

---

## Key Capabilities

- **Unified Bottom-Up & Top-Down Orchestration**: Translates natural-language analysis requests into reproducible multi-step executions (`msconvert`, `Sage`, `FragPipe`, `DIA-NN`, `TopFD`/`TopPIC`, `FLASHDeconv`, `Informed-Proteomics`) with interactive DAG lineage tracking.
- **Closed-Loop Parameter Optimization**: Automatically searches parameter spaces under strict FDR locks with holdout validation, paired statistical testing, isotope-zone physics guards, zero-hit PTM pruning, and an offline Unimod PTM dictionary.
- **Plug-and-Play Tools & Spectral Visualization**: Ships declarative protocol v1 plugins with one-click SHA-256 installation for supported open-source binaries (`Sage`), local folder registration with file previews, dynamic integration of new CLI tools via `plugin-integrator`, and embedded MCP visualization support (e.g., Proteo-Viewer).
- **Local-First & Controllable**: Runs entirely on your own desktop or lab server—no data leaves your machine except LLM API calls you configure—with three human-in-the-loop approval modes (`Ask`, `Auto`, `Full Auto`).

---

## Architecture

![MSRyzen System Architecture](docs/assets/architecture.svg)

MSRyzen separates the **user workbench** (Windows 11 Electron app or Linux web UI) from the **Deep Agents / LangGraph reasoning core** and **local execution runtime**. Tool definitions live declaratively in `plugins/*/plugin.yml`, long-running MS calculations execute in detached workers that survive UI reloads, and every run records inputs, parameters, logs, and outputs under `<workspace>/runs/<run_id>/run.json` for full reproducibility.

---

## Quick Start

### Windows 11 (Portable Desktop App — Recommended)

No Python, Node.js, or administrator privileges required.

1. Download **`MSRyzen-1.0.0-win-x64.zip`** from [Releases](https://github.com/AISI-MS/msryzen/releases) and extract it to a writable folder (e.g., `D:\MSRyzen\`; extracts in ~6 seconds).
2. Double-click **`MSRyzen.exe`** (first launch auto-unpacks the bundled Python 3.12 & Git runtime in a few seconds).
3. Complete the **3-step Setup Wizard**:
   - **Model**: Enter your OpenAI-, Anthropic-, or Gemini-compatible API `Base URL`, `Model ID`, and `API Key`.
   - **Workspace**: Select the folder containing your `.mzML` / `.raw` / `.fasta` files.
   - **Tools**: One-click install `Sage`, or click **Browse** to register locally installed tools (`DIA-NN`, `FragPipe`, `TopPIC`, etc.).

### Linux (Workstation / Server)

Prebuilt static UI is included—**no Node.js required**. Requires Python 3.12+.

```bash
tar -xzf MSRyzen-1.0.0-linux-x64.tar.gz
cd MSRyzen-1.0.0-linux-x64
./install-linux.sh
MSRYZEN_HOST=0.0.0.0 MSRYZEN_PORT=18980 ./start-prod.sh
```

Open `http://127.0.0.1:18980` (or forward port `18980` over SSH) and complete the same 3-step Setup Wizard.

### From Source (Developers)

Requires Python 3.12+ and Node.js 20+.

```bash
python3.12 -m venv .venv && .venv/bin/pip install -e ./agent
npm --prefix ui ci && NEXT_EXPORT=1 npm --prefix ui run build
./start-prod.sh
```

---

## Supported Tools

MSRyzen does not bundle proprietary or installer-only third-party binaries. Built-in manifests support automatic discovery, version checking, and one-click setup where licensing permits (see [docs/INSTALL_GUIDE.md](docs/INSTALL_GUIDE.md) for download links and details):

| Workflow | Tools | Setup |
| --- | --- | --- |
| Bottom-Up DDA | `Sage`, `FragPipe` (MSFragger / Philosopher / IonQuant) | `Sage`: 1-click install; `FragPipe`: local folder register |
| Bottom-Up DIA | `DIA-NN` | Local folder register |
| Top-Down Proteomics | `TopPIC Suite` (`TopFD`/`TopPIC`), `Informed-Proteomics`, `OpenMS FLASHDeconv` | Local folder register |
| Format Conversion | `ProteoWizard msconvert` | Local folder register (native Windows / Wine on Linux) |
| Custom CLI Tools | Any external CLI tool (e.g., `seqkit`, custom scripts) | Ask the agent to integrate via `plugin-integrator` (approval-gated) |
| Visualization | [Proteo-Viewer](https://github.com/AISI-MS/proteo-viewer) or any MCP visualization server | Configure in **Settings → MCP Servers** |

---

## MCP Visualization & External Services

MSRyzen connects to external visualization and domain services over standard **MCP** (`HTTP` Streamable HTTP or `Stdio`). Our companion interactive spectral viewer, **[Proteo-Viewer](https://github.com/AISI-MS/proteo-viewer)**, runs both standalone (native browser upload & inspection) and as an MCP server (`/mcp/`).

### Configure in the UI (Recommended)

1. Start your MCP server (for Proteo-Viewer, see [AISI-MS/proteo-viewer](https://github.com/AISI-MS/proteo-viewer#quick-start); default MCP endpoint is `http://127.0.0.1:18982/mcp/`).
2. In MSRyzen, open **Settings → MCP Servers → Add Server**, enter a name (e.g., `proteo-viewer`), choose **HTTP** (URL) or **Stdio** (command + args), and save.
3. Discovered MCP tools become available in chat automatically. Returned visualization URLs render inline as compact preview chips and open directly in MSRyzen's right-hand preview pane.

### Configure via `mcp_servers.json` (Optional / Headless Linux)

Settings are stored in `%APPDATA%\MSRyzen\mcp_servers.json` (Windows) or `$MSRYZEN_DATA_DIR/mcp_servers.json` (Linux):

```json
{
  "schema_version": 1,
  "mcpServers": {
    "proteo-viewer": {
      "transport": "http",
      "url": "http://127.0.0.1:18982/mcp/",
      "enabled": true,
      "timeout_s": 60
    }
  }
}
```

---

## Example Prompts

Once your workspace and tools are ready, try prompts such as:

- **Bottom-Up DDA Search**: *"Run a standard Sage database search on `data/sample.mzML` against `data/human.fasta` with 4 threads and summarize the 1% FDR PSM and peptide counts."*
- **Top-Down Parameter Optimization**: *"Use `data/R1.mzML` for parameter tuning and `data/R2.mzML` as a holdout set with `human_histone.fasta`. Run TopFD + TopPIC baseline first, then optimize mass tolerance and shift parameters under a fixed 1% FDR lock and report paired statistical significance."*
- **Integrate a New Tool**: *"Download the latest release of `<tool>` for my OS and integrate it as a user plugin so we can run it directly from chat."*

---

## Citation

If you use MSRyzen in your research, please cite:

```bibtex
@article{liao2026msryzen,
  title   = {MSRyzen: An Agentic Platform for Unified Proteomics Analysis and Evidence-Centric Visualization},
  author  = {Liao, Yucheng and Cheng, Jubao and Xiao, Zexu and Yi, Tao and Ding, Jiaxiang and Zhang, Weijie},
  journal = {ChemRxiv},
  year    = {2026},
  doi     = {10.26434/chemrxiv.15012582/v1},
  url     = {https://doi.org/10.26434/chemrxiv.15012582/v1}
}
```

## License & Third-Party Notices

See [desktop/LICENSE_NOTICE.md](desktop/LICENSE_NOTICE.md) for licensing details covering bundled components (`langgraph-api` Elastic License 2.0, PSF Python, Electron/Chromium, GPLv2 Portable Git). External mass spectrometry tools retain their respective upstream licenses.
