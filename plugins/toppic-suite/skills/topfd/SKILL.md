---
name: topfd
description: >-
  Top-down spectral deconvolution (TopFD). Converts raw .mzML/.mzXML spectra into
  deconvolved .msalign and .feature files required by TopPIC.
---

# TopFD (Top-down Spectral Deconvolution)

## 何时使用

- 在运行 TopPIC 之前，对原始 top-down `.mzML` 或 `.mzXML` 文件进行质谱反卷积（deconvolution）和特征检测（feature detection）。
- 通过 `run_tool(tool="topfd", inputs={"spectra": "<path.mzML>"}, params={...})` 调用。

## 关键参数

- `activation` (`-a`): 碎裂方式 (`FILE|CID|ETD|HCD|MPD|UVPD`)，默认 `FILE`（从 mzML 元数据读取）。
- `max_charge` (`-c`): 最大电荷态，默认 `30`。
- `max_mass` (`-m`): 最大单同位素质量（Da），默认 `50000`。
- `mz_error` (`-e`): m/z 容差，默认 `0.02`。
- `ms_one_sn_ratio` (`-r`) / `ms_two_sn_ratio` (`-s`): MS1 / MS2 信噪比阈值，默认 `3.0` / `1.0`。
- `ecscore_cutoff` (`-t`): feature 的 ECScore 阈值 `[0, 1]`，默认 `0.1`。
- `env_cnn_cutoff` (`-v`): MS2 envelope 的 EnvCNN 分数阈值 `[0, 1]`，默认 `0.0`。
- `msdeconv` (`-n`): 改用 MS-Deconv 打分（默认使用 EnvCNN）。
- `thread_number` (`-u`): 线程数，不传时按本机核数自动设置。
- `skip_html_folder` (`-g`): 跳过生成 HTML 可视化文件夹（加快运行）。
- 需要根据数据特征或运行结果推理和调节参数、排查反卷积与特征检测异常时，先阅读同目录下的 `PARAMETERS.md`。

## 产物

- `<stem>_ms2.msalign` (`msalign`, 必需): MS2 反卷积谱图，作为 TopPIC 的 `spectra` 输入。
- `<stem>_ms2.feature` (`feature`, 必需): MS2 前体特征表，作为 TopPIC 的 `feature` 输入。
- `<stem>_ms1.msalign` / `<stem>_ms1.feature`: MS1 反卷积谱图与特征。
- `<stem>_feature.xml` / `<stem>_html`: 特征 XML 与可视化报告。

## 结果解读

- 检查 `run.log` 中处理的 MS1/MS2 扫描数与特征数；若下游 TopPIC 鉴定数偏低，核查反卷积覆盖率、`max_charge`/`max_mass` 是否截断，以及 `ms_two_sn_ratio` 是否过严。
