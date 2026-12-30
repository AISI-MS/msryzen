---
name: toppic
description: >-
  Top-down proteoform identification (TopPIC). Searches deconvolved .msalign
  spectra (and optional .feature) against a protein FASTA database to identify
  PrSMs and proteoforms.
---

# TopPIC (Top-down Proteoform Identification)

## 何时使用

- 对已反卷积的 top-down 谱图（`*_ms2.msalign`，可选同名 `*_ms2.feature` 作为 `feature` 输入）进行数据库搜索，鉴定 PrSM 与蛋白形式（proteoform）。
- 原始 `.mzML`/`.mzXML` 必须先用 `topfd` 反卷积得到 `.msalign` 与 `.feature`。
- 通过 `run_tool(tool="toppic", inputs={"database": "<path.fasta>", "spectra": "<path_ms2.msalign>", "feature": "<path_ms2.feature>"}, params={...})` 调用。

## 关键参数

- `decoy` (`-d`): 是否使用反转 decoy 库估计 FDR（默认 `false`）。使用 `FDR` 截断时必须开启。
- `spectrum_cutoff_type` (`-t`) / `spectrum_cutoff_value` (`-v`): 谱图层截断类型（`EVALUE` 或 `FDR`）及阈值，默认 `EVALUE` / `0.01`。FDR 模式下 `0.01` 表示 1% FDR。
- `proteoform_cutoff_type` (`-T`) / `proteoform_cutoff_value` (`-V`): 蛋白形式层截断类型及阈值，默认 `EVALUE` / `0.01`。
- `mass_error_tolerance` (`-e`): 质量容差（ppm，整数），默认 `10`。开启 `lookup_table=true` 时仅支持 `5`、`10`、`15`。
- `num_shift` (`-s`): 每个 PrSM 允许的最大意外质量偏移数 (`0|1|2`)，默认 `1`。
- `min_shift` (`-m`) / `max_shift` (`-M`): 意外偏移质量范围（Da），默认 `-500` / `500`。
- `fixed_mod` (`-f`): 固定修饰（`C57`、`C58` 或修饰文件路径）。
- `no_topfd_feature` (`-x`): 无 TopFD feature 文件时设为 `true`。
- `thread_number` (`-u`): 线程数，不传时按本机核数自动设置。
- `skip_html_folder` (`-g`): 跳过生成 HTML 可视化文件夹。
- 需要根据数据特征或运行结果推理和调节参数、排查异常产出时，先阅读同目录下的 `PARAMETERS.md`。

## 产物

- `<stem>_toppic_prsm.tsv` / `<stem>_toppic_prsm_single.tsv` (`prsm_tsv`): PrSM 鉴定表。
- `<stem>_toppic_proteoform.tsv` / `<stem>_toppic_proteoform_single.tsv` (`proteoform_tsv`): 蛋白形式鉴定表。

## 结果解读

- TopPIC TSV 文件顶部带有参数前言块（以 `Data file name\t` 为真正的数据表头行）。
- 可运行 `scripts/summarize.py --tables <*_toppic_proteoform_single.tsv>` 统计蛋白形式数、去重蛋白登录号数与截断口径（`evalue_cutoff` vs `as_exported`）。
- 注意区分 PrSM 数（谱图匹配数）、Proteoform 数（蛋白形式表行数）和 Protein 数（去重 `Protein accession` 数）。
