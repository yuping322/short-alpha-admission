# 正式策略实现目录

这里只放已经纳入统一工程治理的固定策略版本，不放 notebook、参数扫描、失败分支和外部研究 workstream。

当前实现：

| 模块 | 注册版本 | 状态 | 说明 |
|---|---|---|---|
| `e5c.py` | `e5c/d10_v1` | 工程已迁移 | 读取相邻 analysis_v2 factor cache；公式仍是 proxy |
| `industry_heat_regime.py` | `industry_heat/tradable_diffusion_v1` | 工程已迁移 | registry 默认版本，PIT 行业映射 + 市场 gate |
| `industry_heat.py` | `industry_heat/focused_d3_v2` | rejected baseline | 只用于专项回归，不是默认 registry 版本 |
| `lhb.py` | `lhb_overlay/vendor_event_v1` | 工程已迁移 | T+1 VWAP、D3；真实发布时间待审计 |
| `moneyflow.py` | `moneyflow_repair/v1` | 工程已迁移 | T+1 VWAP、D5；未来收益不进入信号层 |

策略模块只负责构造固定版本信号和观测字段。执行、收益、benchmark、组合、评测和准入决策由公共模块完成。

新策略在外部项目完成研究，冻结后按 [STRATEGY_IMPORT_GUIDE.md](../../../../docs/guides/STRATEGY_IMPORT_GUIDE.md) 迁入。迁入后的最小正式文件是策略模块、strategy card、approved profile 和固定小型测试 fixture；外部研究目录不进入本项目。
