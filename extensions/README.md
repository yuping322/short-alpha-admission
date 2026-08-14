# short-alpha-admission-extensions

这是 `short-alpha-admission` 的高频变化扩展项目。核心项目负责稳定的三阶段流程、数据/信号/成交契约、复核框架和产物协议；本目录负责具体业务内容。

## 这里放什么

- `src/short_alpha_admission_extensions/strategies/`：具体策略 builder；
- `src/short_alpha_admission_extensions/data_sources/`：具体供应商和本地数据适配器；
- `src/short_alpha_admission_extensions/policies/`：可版本化的策略控制政策；
- `src/short_alpha_admission_extensions/integrations/`：外部系统 bridge；
- `src/short_alpha_admission_extensions/research/`：仅保留历史/回归用研究辅助代码，不能被 profile 当作运行阶段，也不会授予 `RESEARCH` 状态；
- `resources/strategy_cards/`：策略卡；
- `resources/profiles/`：策略 profile；
- `resources/config/`：roster、regime policy 和其他运行配置。

资源只位于包内的 `src/short_alpha_admission_extensions/resources/`。源码 checkout
和 wheel 安装都从这个唯一位置读取策略卡和 profile，不再维护根目录软链接。

新增策略或数据源只应修改本项目。核心包不应为了增加一个策略、数据源或配置而修改。

外部研究完成后，只有冻结的正式实现、Strategy Card 和 profile 才能进入本项目运行；
研究目录和未注册 card 只能作为证据或回归材料，不能进入默认 roster。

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

核心只通过已安装的 entry point 发现 registry、data-source catalog 和资源目录。
源码开发也必须先执行 editable install；不存在 checkout 路径 fallback，也不接受第二套资源根目录环境变量。

扩展项目依赖核心公开的 `contracts` 和 plugin API，不应直接依赖核心 workflow、review 或 artifact writer。每次正式运行都会把扩展版本、API 版本和源码 hash 写入 RunPlan/Manifest，确保扩展更新不会改变已完成运行的身份。
