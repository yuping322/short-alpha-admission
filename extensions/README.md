# short-alpha-admission-extensions

这是 `short-alpha-admission` 的高频变化扩展项目。核心项目负责稳定的三阶段流程、数据/信号/成交契约、复核框架和产物协议；本目录负责具体业务内容。

## 这里放什么

- `src/short_alpha_admission_extensions/strategies/`：具体策略 builder；
- `src/short_alpha_admission_extensions/data_sources/`：具体供应商和本地数据适配器；
- `src/short_alpha_admission_extensions/policies/`：可版本化的策略控制政策；
- `src/short_alpha_admission_extensions/integrations/`：外部系统 bridge；
- `resources/strategy_cards/`：策略卡；
- `resources/profiles/`：策略 profile；
- `resources/config/`：roster、regime policy 和其他运行配置。

资源实际位于包内的 `src/short_alpha_admission_extensions/resources/`，根目录
`resources/` 是指向它的兼容软链接。这样源码 checkout 仍保持清晰的项目布局，
同时 wheel 安装也会携带策略卡和 profile，不依赖核心仓库中的文件。

新增策略或数据源只应修改本项目。核心包不应为了增加一个策略、数据源或配置而修改。

## 安装

在仓库 checkout 中：

```bash
pip install -e .
pip install -e ./extensions
```

## 独立验证

```bash
cd extensions
../.venv/bin/python -m pytest -q
python -m build --wheel
```

扩展测试独立验证插件 API、数据源字段适配和随 wheel 发布的资源；核心测试不再承担具体供应商映射的正确性。

核心通过 entry point 发现本项目的 registry 和 data-source catalog。未安装 entry point 的源码开发场景由核心提供 checkout fallback，因此测试和本地运行仍可直接使用 `extensions/src`。

如果扩展项目与核心项目不在同一个 checkout，可设置 `SAA_EXTENSIONS_ROOT` 指向扩展项目根目录；核心会从该目录读取 `resources/`，而不会把资源复制回核心项目。

扩展项目依赖核心公开的 `contracts` 和 plugin API，不应直接依赖核心 workflow、review 或 artifact writer。每次正式运行都会把扩展版本、API 版本和源码 hash 写入 RunPlan/Manifest，确保扩展更新不会改变已完成运行的身份。
