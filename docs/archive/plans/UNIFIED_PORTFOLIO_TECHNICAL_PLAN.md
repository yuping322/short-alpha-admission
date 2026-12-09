> 归档：2026-12-09。本文不再描述现行系统。
> 现行说明见 docs/ARCHITECTURE.md 与 docs/operations/CURRENT_STATE.md。
> 下文保留原样，供对照历史方案。

# 统一组合盘技术改造方案

## 1. 目标与结论

正式盘和候选盘合并为一个 SAA 组合账本。策略是否贡献 NAV 不再由
`ACTIVE/SHADOW` 决定，而只由经人工批准的 Factor Portfolio Engine（FPE）
`Portfolio Release` 中 `allocation > 1e-9` 决定。

SAA 不再计算或覆盖策略预算。SAA 负责策略信号、账户级合并、确定性风险投影、
模拟成交、持仓、PnL、证据与运行故障；FPE 负责策略选择和 allocation。

## 2. 状态模型化简

旧 `run_state` 同时表达资金、观察、治理结论和运行故障。新模型拆成三个正交维度：

| 旧状态 | 新表达 | 是否运行 | 是否贡献 NAV |
|---|---|---:|---:|
| ACTIVE | `enabled=true`, `allocation>0` | 是 | 是 |
| SHADOW | `allocation=0`；仅 `observe_when_zero=true` 才观察 | 可选 | 否 |
| REJECTED | `enabled=false`, `disabled_reason=rejected` | 否 | 否 |
| SUPERSEDED | `enabled=false`, `superseded_by=<id>` | 否 | 否 |
| ERROR_BLOCKED / DATA_BLOCKED | 当日 receipt=`BLOCKED/FAILED` + reason | 当日失败 | 否 |
| ARCHIVED | 库存保留属性 | 否 | 否 |

新 profile 不写 `run_state`。旧 `admission_config/1.1` 冻结账本仍可读取，加载器只做兼容归一化。
当日 receipt 统一为 `SUCCEEDED / BLOCKED / FAILED / SKIPPED`；`NO_SIGNAL` 是
`SUCCEEDED` 且 `signal_count=0`，不是生命周期状态。

## 3. 权威边界与运行流

```text
SAA 策略证据 -> FPE 优化/硬约束 -> Portfolio Release -> 人工 approval
                                                        |
SAA 稳定 roster -> allocation overlay -> 策略目标 -> 按股票合并
                                                        |
                                             账户级风险投影
                                                        |
                               feasible target -> orders/fills/PnL
```

SAA 当前执行边界只接受 `portfolio_release/1.0` 且
`decision_level=STRATEGY_BUDGET`。加载时 fail closed 校验：

- release status、post-solve audit 与 hard violations；
- release ID、decision hash、policy hash；
- allocation 非负且唯一，allocation 与 cash 合计为 1；
- `selected` 必须严格等价于 `allocation > epsilon`，它只是校验字段；
- 生效日期、策略 roster、版本和禁用策略零 allocation；
- FORWARD paper 必须有与 release ID、decision hash、policy hash 和 release 文件哈希精确绑定的人工批准回执。

账本冻结完整 enabled roster、Card/插件源码、执行合同、FPE decision level 和 policy hash。
每个 session 冻结当日 release/approval 哈希与 decision hash。因此同一政策下可以再平衡；
换政策、换 roster 或换计算代码必须切新账本。

## 4. 账户级风险层

旧逻辑只在策略内部检查单票和行业，多个策略同时持有同一股票时会漏掉组合超限。
新流程在下单前生成两层不可变目标：

1. `requested_portfolio_weight = sleeve_target_weight * allocation`；
2. 按 `signal_date + stock_code` 合并重复暴露；
3. 依次投影单票、行业、总仓位上限；
4. `feasible_portfolio_weight` 才进入执行；
5. 被裁剪部分保持现金，不重新排名、不做 alpha 优化、不转配其他股票。

行业上限启用时必须有 point-in-time 行业数据，缺失即 fail closed。session 输出
`portfolio_targets.parquet` 和 `risk_projection.parquet`，保留 requested、feasible 和 reason codes。

默认统一 profile 上限为总仓位 80%、单票 5%、行业 25%。Card 的策略上限仍是独立硬门。

## 5. 已实施改动

- `admission_config/1.2`：allocation 派生参与角色、观察开关、禁用原因、账户风险配置；
- FPE Portfolio Release/approval 的无依赖消费者合同；
- paper init/session 写入并校验 FPE provenance；
- 零 allocation 默认不下单，观察必须显式启用；
- 所有策略目标之后统一做股票合并和账户风险投影；
- Python preset `unified_portfolio_v1` 提供完整 roster，不再打包运行时 YAML；
- FPE short-alpha adapter 输出 1.2 profile，不再生成 ACTIVE/SHADOW；
- 包内 `daily` 成为唯一统一调度入口，`paper` 负责单账本初始化、运行和检查；
- ops/tools shell 运行入口不再属于公开接口，旧账本仅通过兼容读取器保留。

## 6. 切换步骤

1. FPE 生成 `STRATEGY_BUDGET` release；外部委员会审批流程生成
   `portfolio_release_approval/1.0`，用途为 `FORWARD_PAPER`，并精确绑定 release 文件哈希。
2. 收盘前创建统一账本：

   ```bash
   .venv/bin/python -m short_alpha_admission paper \
     --date YYYY-MM-DD --book unified_portfolio_v1 --set paper.action=cutover \
     --portfolio-release /absolute/path/portfolio_release.json \
     --portfolio-approval /absolute/path/portfolio_approval.json
   ```

3. 配置 `SAA_PORTFOLIO_RELEASE_ROOT`（按 `trade_date=YYYY-MM-DD` 分区），只调度：

   ```bash
   .venv/bin/short-alpha-admission daily --date YYYY-MM-DD \
     --portfolio-release "$SAA_PORTFOLIO_RELEASE_ROOT" \
     --portfolio-approval "$SAA_PORTFOLIO_RELEASE_ROOT"
   ```
4. 对旧正式账和候选分片账写 cutover closure；历史只读保留，未成交单不迁入新账。
5. 连续核对至少五个交易日的 release hash、requested/feasible target、成交和 NAV 后移除旧 cron。

## 7. 改动规模与复杂度收益

这是中等规模改造：涉及配置/合同、paper 执行链、账本冻结、FPE adapter 和运维入口；
策略 builder、数据 provider、成交模型及历史账本不需重写。

切换后从“1 个正式账 + N 个候选分片账、2 套 scheduler/runner/index”收敛为
“1 个组合账、1 套 scheduler/runner/report”。执行路径从 2 条降为 1 条，资金参与判断从
7 状态枚举降为 `enabled + allocation`，故障只存在于当日 receipt。

本次与五命令/Python 配置收敛一起落地后，当前工作区相对主干删除约 12,000 行旧
ops/tools/YAML/重复测试与文档实现，新增约 4,000 行包内服务、稳定合同、schema 和测试，
净减少约 8,000 行。这个数字包含相邻的入口和配置清理，不能全部归因于双盘合并；仅从运行
状态空间看，收益仍是把两套 NAV、两套 pending order、候选分片及跨盘重复持仓收敛成
一个组合账、一个调度入口和一个风险投影链。旧冻结账只读保留，不再维持可运行的兼容入口。
