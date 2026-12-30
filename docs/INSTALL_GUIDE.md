# MSRyzen 1.0.0 Tool Installation Guide

MSRyzen does **not** redistribute third-party mass spectrometry binaries inside the installer package. On first launch, open **Settings → Tools** to inspect availability, install supported open-source tools with one click, download external tools from official sources, or register existing installations.

## 1. Tool Discovery Precedence

MSRyzen resolves each tool in this exact order (first match wins):

1. **Custom path (`user_location`)** — saved via **Settings → Tools** (`$MSRYZEN_DATA_DIR/tool_locations.yml`). Accepts either the installation directory or the full executable path, regardless of folder name or version number.
2. **Default config (`config_location`)** — repository/package `config/tool_locations.yml` (empty by default in the Windows standalone package).
3. **Managed directory (`managed`)** — `$MSRYZEN_DATA_DIR/tools/<plugin_id>/<version>/<platform>/`, populated by one-click **Install**, `install_tool`, or `python -m msryzen.runtime.toolkit install <plugin_id>`.
4. **System `PATH` (`path`)** — executables already available on the operating system `PATH`.

> Tip: If you already have another version installed in a custom directory (for example `D:\bio\sage-custom\` or `/opt/tools/toppic/`), click **Browse**, select the directory or executable, click **Save**, and MSRyzen will immediately use it.

## 2. Built-in Tool Matrix & Official Sources

| Plugin ID | Version | License | Redistributable | Install Mode | Official Source |
| --- | --- | --- | --- | --- | --- |
| `sample-manifest` | `1.0.0` | MIT | Yes | Built-in (uses bundled Python) | Included |
| `sage` | `0.14.7` | MIT | Yes | **One-click / CLI / Agent (`install_tool`)** — SHA-256 verified archive | [GitHub v0.14.7](https://github.com/lazear/sage/releases/tag/v0.14.7) |
| `toppic-suite` | `1.8.1` | Apache-2.0 | Yes | Manual (`win-64` requires upstream registration form) / source build (`linux-64`) | [TopPIC Register](https://www.toppic.org/software/toppic/register.html) / [GitHub](https://github.com/toppic-suite/toppic-suite/releases/tag/v1.8.1) |
| `openms` | `3.5.0` | BSD-3-Clause | Yes | Manual installer (`.exe` / `.deb`) | [GitHub 3.5.0](https://github.com/OpenMS/OpenMS/releases/tag/release/3.5.0) |
| `fragpipe` | `24.0` | Academic-NonCommercial | No | Manual installer (`win-64` bundles JRE; `linux-64` requires Java 17+) | [GitHub 24.0](https://github.com/Nesvilab/FragPipe/releases/tag/24.0) |
| `diann` | `1.8.2` | Academic-NonCommercial | No | Manual installer | [GitHub Releases](https://github.com/vdemichev/DiaNN/releases) |
| `msconvert` | `3.0.26058` | Apache-2.0 | No | Manual installer (native on Windows; Wine on Linux) | [ProteoWizard](https://proteowizard.sourceforge.io/download.html) |
| `informed-proteomics` | `1.1.7867` | BSD-2-Clause | No | Manual archive (native on Windows; Wine on Linux) | [GitHub v1.1.7867](https://github.com/PNNL-Comp-Mass-Spec/Informed-Proteomics/releases/tag/v1.1.7867) |

## 3. Declarative Auto-Install Protocol (`plugin.yml`)

Built-in open-source tools opt into automatic SHA-256 verified installation strictly via `plugins/<plugin_id>/plugin.yml`:

```yaml
protocol: 1
id: sage
version: "0.14.7"
license: {spdx: MIT, redistributable: true}
platforms:
  linux-64:
    acquire:
      source: url
      url: https://github.com/lazear/sage/releases/download/v0.14.7/sage-v0.14.7-x86_64-unknown-linux-gnu.tar.gz
      sha256: e3dc6b41015cb167574f6c82525b75e946c094f30bd700271b05c051c30cbe8a
      format: tar
      strip_components: 1
    bin_dir: "."
```

Security invariants enforced by `agent/msryzen/runtime/toolkit.py`:

- Only built-in plugins with `license.redistributable: true`, `source` not in `{manual, build}`, credential-free `https://` URL (including redirects), and a 64-hex `sha256` digest are eligible.
- Downloads are streamed with a 512 MiB cap, verified against SHA-256 before extraction, extracted with path-traversal and symlink rejection, atomically moved into place, and probed via `resolve_program`.
- In chat, `install_tool` asks for explicit approval in `ask`/`auto` modes; in `yolo` mode it runs directly when a declared installable tool is missing.

### CLI Usage

```bash
python -m msryzen.runtime.toolkit status
python -m msryzen.runtime.toolkit install sage
```

## 4. Integrating Custom or Third-Party Open-Source CLI Tools

If a tool is not listed above, download/install it (or ask the assistant to fetch a tool into your workspace), then ask MSRyzen to register it:

- The main agent delegates to the isolated **`plugin-integrator`** subagent.
- It inspects `--help` / flags, authors strict protocol v1 `plugin.yml`, `tool.yml` (declarative `command.args` only), and `SKILL.md`.
- It dry-runs `validate_user_plugin` first, then calls `install_user_plugin` (always requires explicit human approval).
- Registered custom plugins appear under **Settings → Tools** with a **Custom** badge and can be removed at any time.

## 5. Version Compatibility Detection

Plugins declaring `version_probe` in `plugin.yml` (`sage`, `fragpipe`, `diann`, `openms`) run a bounded, cached local banner check when probing ready tools. If a user registers a different installed version (for example `sage 0.14.6` vs expected `0.14.7`, or `DIA-NN 2.x` vs expected `1.8.2`), **Settings → Tools** and the first-run **Setup Guide** display an inline version mismatch warning while keeping the tool usable.

## 6. Troubleshooting

- **First-run setup guide**: launches automatically when model or workspace is unconfigured; reopen anytime from **Settings → Setup guide**.
- **TopPIC on Linux**: upstream `toppic-suite` does not publish precompiled Linux binaries on GitHub Releases or Bioconda; build from the official `v1.8.1` source tarball (`cmake` + `make`) and register the build directory in **Settings → Tools**. Prebuilt Windows archives are available after registration at `https://www.toppic.org/software/toppic/register.html`.
- **Behind a proxy**: set `HTTPS_PROXY` / `HTTP_PROXY` before launching MSRyzen (standard `urllib` HTTP/HTTPS proxies are supported).
- **Windows FragPipe `JAVA_HOME`**: if the bundled `jre/` or `jdk/` folder exists under the FragPipe root, MSRyzen automatically injects `JAVA_HOME` and `PATH` without requiring global environment changes.
- **Custom Windows paths**: verify **Settings → Tools** points to the extracted tool folder (or exact `.exe`/`.bat`) and click **Save** to re-probe immediately.
