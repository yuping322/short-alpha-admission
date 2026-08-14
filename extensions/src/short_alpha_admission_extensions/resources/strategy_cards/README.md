# 正式策略登记卡

这里存放已经纳入本项目治理范围的 strategy card。它们不是代码，也不是示例；card 用来记录策略定义、迁移证据、治理状态和后续动作。

正式 forward roster 以 `resources/profiles/*.yaml` 中被入口明确选定的 profile 为准。不要根据本目录下 card 的数量或文件名推断当前正式 forward 策略集合；目录中同时包含正式 roster 组件、已登记的研究候选、历史业务基线和外部迁入证据。

## 目录分层

- **正式 forward roster**：由运行命令显式传入的 profile 决定。`ACTIVE`/`SHADOW` 仅表示 paper 账本中的参与方式，不等于生产交易批准。
- **研究候选**：外部研究阶段的材料不属于本系统运行流程；只有完成迁入、登记和准入检查后，才进入这里的治理范围。
- **历史业务基线**：只有仍在 registry 中、用于复现审批结论或运行对照的基线才保留；它们使用当前唯一信号实现，不保留兼容入口或旧数据通道。
- **未注册 card**：运行资源目录禁止存放未注册 card。被拒绝且无执行实现的历史结论归档到 `docs/archive/`，不随 wheel 发布。
- **import package**：外部候选或旧代码正式迁入时形成的证据包与登记卡，用于说明来源、版本、可复现证据和当前治理状态。import validation 通过只说明迁入可复现，不等于收益假设或生产准入已经获批。

第一批迁移基线卡：

| card | 当前代码来源 | 当前状态 | 下一步 |
|---|---|---|---|
| `e5c.yaml` | `strategies/e5c.py` | import_validation，证据为 proxy | 长期 paper 后再做参数研究 |
| `industry_heat_tradable_diffusion.yaml` | `industry_heat_regime.py` | admission_validated，Window | 纸面验证；不覆盖 focused Reject |
| `moneyflow_repair.yaml` | `strategies/moneyflow.py` | import_validation | D5 已接通；收益研究后置 |
| `lhb_overlay.yaml` | `strategies/lhb.py` | import_validation | 盘后可知时间为当前假设；收益研究后置 |

规则：

- card 定义策略是什么，Python 定义如何构建信号；registry 会校验 ID、版本、持有期、执行价和角色；
- card 状态为 Reject 不等于删除已正式迁入的基线代码；它仍可用于复现当前终审结论；
- 目录中出现大量 E5c/LHB/flow 变体，通常表示迁入证据或历史对照，不等于 production approved；正式 forward 集合始终以运行命令选定的 profile 为准；
- 外部候选完成验证后，按正式迁入包形成 card，再把稳定信号实现整理到 `extensions/src/short_alpha_admission_extensions/strategies/`；
- 修改公式、阈值、持有期、gate 或 entry model 必须增加版本。
