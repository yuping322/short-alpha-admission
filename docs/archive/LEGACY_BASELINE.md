# 旧程序冻结基线

> 文档状态：历史归档。用于复现和校验冻结基线，不代表当前运行入口或当前程序状态。

## 已冻结 Run

```text
run_id: legacy_baseline_20260712
path: output/short_alpha_review/runs/legacy_baseline_20260712
manifest_sha256: 58cc89022ada73ecdc3d00dd262927b64df24fc836eec961b7522a43e761d0e0
qsearch_commit: 2f8b9884225e02ce3c6a4465b4e0a846759cd385
analysis_v2_version: 2.0.1
analysis_v2_commit: befafac075435132fee4ff38640d0c25f77e0cfb
analysis_v2_wheel_sha256: d259f6383448c75c8fcff63a125547b39f366a0617d125e8a66cf726d31ed6b7
```

冻结时间：`2026-07-12 22:10 Asia/Shanghai`。

## 内容

- 旧程序完整输出 20 个文件；
- 3,139 条策略日记录；
- 240,062 条信号记录；
- 4,514 个实际输入文件的逐文件 size、mtime、SHA256；
- 25 个股票池内缺失输入的记录；
- CLI 参数和 config SHA256；
- qsearch Git SHA、branch、dirty 状态和 tracked diff hash；
- analysis_v2 锁文件、wheel、版本和当前工作树状态；
- Python、平台和核心包版本；
- 所有输出文件 SHA256 和聚合 hash。

目录和文件已设置为只读。冻结工具拒绝覆盖已有 run ID。

## 验证

完整验证，包括重新读取并哈希所有当前输入：

```bash
./.venv/bin/python tools/verify_legacy_baseline.py
```

只验证冻结 artifact、配置、输出和 analysis_v2 wheel：

```bash
./.venv/bin/python tools/verify_legacy_baseline.py --skip-input-content
```

## 与旧 latest 的差别

`output/short_alpha_review/latest/` 生成于 `2026-07-07`，不是正式 golden baseline。当前 HEAD 的旧脚本已把资金流修复策略 ID 固定为 `structure_repair`，而旧 latest 使用 `moneyflow_repair`；主要收益数值一致，但标识和缺点标签不同。

正式迁移比较必须以 `legacy_baseline_20260712` 为准，并在新系统中把 `structure_repair` 显式映射到正式 ID `moneyflow_repair`，不能继续拿可变的 latest 比较。
