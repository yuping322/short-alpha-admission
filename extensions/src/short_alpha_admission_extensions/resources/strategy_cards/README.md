# 正式策略登记卡

这里存放已经纳入本项目治理范围的 strategy card。它们不是代码，也不是示例；card 用来记录策略定义、迁移证据、治理状态和后续动作。

正式 forward roster 以 `config/strategy_profiles/forward_paper_daily_v6.yaml` 为准。不要根据本目录下 card 的数量或文件名推断当前正式 forward 策略集合；目录中同时包含正式 roster 组件、研究候选、legacy 基线和外部迁入证据。

## 目录分层

- **正式 forward roster**：当前纳入 forward paper daily 组合/影子跟踪的策略集合，入口是 `config/strategy_profiles/forward_paper_daily_v6.yaml`。其中 `ACTIVE` 只表示参与 paper-NAV，不等于生产交易批准；`SHADOW` 表示保留在正式 forward 观测中但不分配组合权重。
- **研究候选**：用于参数、信号、门控或 entry model 研究的 card/变体。大量 E5c、LHB、flow 相关变体属于研究候选或实验记录，必须完成相应验证并按治理流程迁入后，才可能进入 formal forward roster。
- **legacy**：用于复现历史终审结论、对照旧实现或保留被拒绝/未批准证据的基线。legacy card 可以保留在目录中，但不代表 production approved，也不自动进入默认 registry 或 forward roster。
- **import package**：外部候选或旧代码正式迁入时形成的证据包与登记卡，用于说明来源、版本、可复现证据和当前治理状态。import validation 通过只说明迁入可复现，不等于收益假设或生产准入已经获批。

第一批迁移基线卡：

| card | 当前代码来源 | 当前状态 | 下一步 |
|---|---|---|---|
| `e5c.yaml` | `strategies/e5c.py` | import_validation，证据为 proxy | 长期 paper 后再做参数研究 |
| `industry_heat.yaml` | `strategies/industry_heat.py` | rejected baseline | 只保留专项回归，不进默认 registry |
| `industry_heat_tradable_diffusion.yaml` | `industry_heat_regime.py` | admission_validated，Window | 纸面验证；不覆盖 focused Reject |
| `moneyflow_repair.yaml` | `strategies/moneyflow.py` | import_validation | D5 已接通；收益研究后置 |
| `lhb_overlay.yaml` | `strategies/lhb.py` | import_validation | 盘后可知时间为当前假设；收益研究后置 |

规则：

- card 定义策略是什么，Python 定义如何构建信号；registry 会校验 ID、版本、持有期、执行价和角色；
- card 状态为 Reject 不等于删除已正式迁入的基线代码；它仍可用于复现当前终审结论；
- 目录中出现大量 E5c/LHB/flow 变体，通常表示研究候选、迁入证据或历史对照，不等于 production approved；正式 forward 集合始终以 `config/strategy_profiles/forward_paper_daily_v6.yaml` 为准；
- 外部候选完成验证后，按正式迁入包形成 card，再把稳定信号实现整理到 `src/short_alpha_admission/strategies/`；
- 修改公式、阈值、持有期、gate 或 entry model 必须增加版本。
