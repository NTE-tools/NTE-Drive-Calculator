# UETools V6 Combat 战报采集交接单

请战报开发者基于当前 UETools 主线，恢复实时 Buff 观测、逐击实际伤害修正和公式实际读取。先核对主线与旧分支的差异，三项统一验收，不逐项构建猜测版。

**2026-12-13 北京时间，最新核对战报 #16。普通战报能启动、结算和保存，但三项实际证据仍缺失。** 和 #14 不同，当前主线明确省略了执行与 ASC 观测，逐击序列化固定输出空值。不能继续把旧版的兼容性错误当作本版已证实的原因。

## 1. #16：这次采到了什么

| 检查 | 结果 |
| --- | --- |
| 会话 | 23:09:56.642 至 23:10:49.477，非深渊，手动停止。按 Calc 操作标识关联启动、保存日志与本地战报、时间轴；另按 Core 采集标识核对原生摘要、记录和全部逐击。两层标识不是同一个值。 |
| 启动 | 本场日志耗时 656 ms，其中启动 RPC 47 ms、等待 0 ms。未见本场 `control timeout`，不推断间歇超时已经消失。 |
| 正式战报 | 3 名角色，136 条对外伤害均有角色归属，序号 1–136 连续、命中标识唯一。逐击合计 1,749,826，与摘要一致；扣除时停后 34.767 秒，DPS 50,330.34。摘要和时间轴原记录 SHA-256 复核通过。 |
| 完整性 | `axis_complete=1`、`transportComplete=true`，但 `native_capture.complete=false`、`sourceCoverage=unknown`。原因为 `source_coverage_unverified` 和 `stop_boundary_immediate`。已保存序列完整，不保证源端没有漏采。 |

### #16 的「浊燃」：前台角色、触发环合和后续结算要分开

- 用户确认没有切出残虹。3 次前台观测依次是安魂曲 → 早雾 → 安魂曲，符合描述。上下文标记为 `last_observed_only`，不是连续切人日志。
- 以首击为 0 秒。4.508 秒的早雾 `GA_Sagiri_QTE` 入场攻击单独记了 1 击、5,872 伤害。9.151 秒起的 30 条「浊燃」另计 632,512 伤害。原生 `attackerCharacterId=1036`、攻击者名及属性快照均指向残虹，正式归属依据为 `native_character_id`。不是 Calc 按当时站场角色分摊。
- 残虹本场突破 6 阶，已解锁 2 阶被动[「暮落残阳」](docs/reference/counterfactual/character-passives.md)。队友向已浊燃目标施加其他持续伤害效果时，残虹可在后台补层并刷新原浊燃。30 击均见被动和目标的 `Buff_Reaction_5_new_1036`，首跳 2 层，后 29 跳 3 层。该归属符合机制；这些快照不能证明每次施加由哪一击触发。
- **待核对的是反应分类展示，不应直接改角色。** 摘要把这 30 击合为「待映射技能」。旧分支和主线的 `NormalizeReactionDamage` 都将反应与触发技能分开。应保留原生结算者，单独展示已知反应名；没有直接证据时不补造触发者、不把反应改挂到 QTE。详见[本机脱敏对照](output/wheel-reaction-review/reaction.json)。

## 2. 三项证据：先看当前生产端

下表路径相对 [UETools 的 Combat 目录](../NTE-other/UETools-NTE/src/plugins/combat/)。统计的是 #16 已保存的正式记录，**不是**原始排错文件。

| 项目 | #16 可直接复核 | 当前源码与接手重点 |
| --- | --- | --- |
| 实时 Buff | `native_capture.buffEvents[].event.kind` 共 5 条，全是 `initial_presence`，没有实际变化通知。 | `combat_report.cpp:859–877` 将初始状态送入效果事件队列。快照差分另行保存，不能认作真实应用、更新或移除。核对真实通知的生产和传递。 |
| 逐击实际修正 | 136 条 `native_capture.rawHit` 中，`executionId`、`executionEvidence`、`executionObservedUnixUs`、`executionOutputMagnitude` 每个字段均有 136 个显式 `null`。 | `combat_capture.cpp:1473–1475` 注明省略执行与 ASC 观测，固定输出上述空值，另含 `gameplayEffectName`、`maxHpReduction`。不是仅改 Calc 展示或删除空值就能恢复。要验证原生观测、同击关联和正式输出。 |
| 公式实际读取 | 正式逐击没有可核对的 `executionEvidence.applicationEvidence`。不能由此推断实际读取次数为零。 | 旧公式审计依赖执行身份及实际读取证据。#16 未跑旧工具的原始帧审计，不沿用 #14 的审计计数。缓存、面板和 Analysis 推算不能替代读取事实。 |

**本版没有 #16 的原始排错回执。** 记录中 `rawCapture`、`rawCapturePath`、`rawEvidence` 为空。标准 Release 的 `build/paths.props` 定义 `NTE_STRIP_DIAGNOSTICS`；未另启原始证据构建选项时，`combat_report.h:19–23` 关闭 journal，`combat_capture.cpp:2291` 拒绝原始证据请求。不要要求用户在相同版本反复开启排错重打。正常战报应独立获取事实，排错开关只控制原始文件保存。

## 3. 工作区和版本基线

| 仓库 | 核对时状态 | 用途 |
| --- | --- | --- |
| [UETools](../NTE-other/UETools-NTE/) | `main` · `87f268f1` | 当前四组件来源。Combat 目录无本地差异；仓内另有角色快照相关修改，保留现场。 |
| UETools 本地旧分支 | `codex/shared-v6` · `5914806c` | 旧观测源码已进入该提交，并非当前主线漏拿未跟踪文件。只读对照，不整体覆盖主线。 |
| Calc | `test` · `e57433f1`，含工作区修改 | 集成端核对随包文件、清单、验收和回滚。 |
| [Analysis](../NTE-other/nte-analysis-core/) | `pre-release` · `92ca0854` | 只读对照字段、协议和审计口径。 |

- **工作区包，不等于当场已加载 DLL**：d3d12 / Combat 6.1.2、User / Training 6.1.1，四件大小和 SHA-256 与各自共用记录一致。Combat 11,018,410 字节，SHA-256 `252ff3582f20dbe9fb6bb687cf7a708aca29c080e19e9f8bc5576abe96f1c423`。#16 记录的采集 Core 0.4.8 可执行文件摘要与随包文件一致；没有同场 Combat 已加载文件的独立哈希证明。
- **对照顺序**：先对比两分支的 `nte_plugin_combat.vcxproj`、`combat_capture.cpp` 和 `combat_report.cpp`。旧分支列有 `combat_asc_observer.cpp`、`combat_observer_layout.cpp`、`combat_modifier_observer.cpp`、`combat_xiaozhen_execution_probe.cpp` 和 `combat_formula_observation.h`；当前主线目录及工程没有这五项。先与主线维护者确认保留范围，再核对当前构建兼容性及证据语义。
- **可复用范围**：旧分支还保留 `combat_calc_execution_wire.h` 和正式逐击的 `CalcExecutionWire::Write`，可连同观测、关联及缺失语义对照。旧实现依赖旧组件条件编译，不能只复制五份文件或重新打开旧构建开关。三项证据与浊燃显示是不同问题；先按四组件合同核对兼容性，不能承诺旧代码原样可用。
- **旧版负样本 #14，仅作对照**：Combat 6.1.0，140 击，原始文件写入 4,253 条。旧版记录为 `build_mismatch / timestamp_and_image_size`、`read_marker / no_matching_target`；公式审计 140 条、配对 0 条。不要把这些状态套给 #16。历史正式服参考 `origin/ternary-chen` 的 `docs/combat_capture_service.md` 和 `docs/native_execution_probe.md`。SDK 生成、测试服资料或安装成功均不等于当前正式服验收。

## 4. 交回与验收

- [ ] **战报开发**：分别给出三项事实的生产、关联、传递和落库证据，说明适用样本数、实际观察数、缺失原因。区分真实零值与未知，覆盖身份不符、重复、跨会话、主击与反应分量隔离；不把快照或推算当观测。
- [ ] **离线回归**：保留普通战报、原有 DPS 和四组件协作行为；核对诊断关闭及支持诊断时的正式证据。旧公式工具读取 `event.combat.hits`，不能把输入格式不符导致的零帧当作零命中。保留 #14、#16 负样本，不改原记录。
- [ ] **集成端**：只在三项就绪、获准后统一构建。按当时最新清单为变更成员定版，不沿用旧 6.1.0 同号交付许可。Calc 当前 Combat 最低要求 6.1.0，不等于交付版本。核对四成员清单、包记录、保护回执、两条加载路径和回滚；不照搬旧六件方案。
- [ ] **实机复核**：绑定实际加载模块、同场会话和正式记录，分别确认真实 Buff 通知、同次执行同接收方的修正项、身份对应且正常返回的实际读取项。记录未覆盖场景，离线结果不替代实机。

生产修改限另行授权的 Combat 范围。保留各仓未提交改动，不动 DPS、Analysis、采集 Core、Loader、驱动、市场、清理及其余插件，不放宽权限、验签或兼容性判断。扩大范围、提交、推送、打包或部署前另行确认。

## 5. 本地核对入口

- [#16 脱敏统计](output/training-restart-check/report16.json) · [只读核查脚本](output/training-restart-check/audit16.py) · [随包来源](third_party/native-capture/capture/SOURCE.md)。统计文件和脚本只在本机，脚本需对应账号库、日志和工作区包。
- [#14 旧会话核对](output/combat-610-report/verify-14.json) · [#14 旧审计](../NTE-other/UETools-NTE/out/combat-audits-14/result.json)。旧回滚与审计脚本不直接套用于当前版本。
- [Analysis 通知验收](../NTE-other/nte-analysis-core/analysis-core/docs/modeling/callback-evidence.md) · [采集协议](../NTE-other/nte-analysis-core/docs/NATIVE_CAPTURE_PROTOCOL.md) · [公式审计](../NTE-other/nte-analysis-core/analysis-core/examples/audit_formula_capture.rs)。

跨机交接只提供脱敏结果和获准的差异，不外发账号库、私有构建、原始逐击或日志。
