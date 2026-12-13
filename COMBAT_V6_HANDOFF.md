# UETools V6 Combat 战报采集交接单

请原战报开发者在现有 UETools V6 Combat 中恢复实时 Buff 观测、逐击实际伤害修正和公式实际读取，三项统一修复后再由集成端构建一次。

**交接基线：2026-12-13，北京时间｜最近核实的样本：战报 #14｜三项均未恢复。** 本文是本地交接材料，不是发行说明。未提交、未部署，不含账号和原始逐击数据。

## 1. 接手先做什么

1. **先确认使用的是带未提交改动的工作区。** 先读 Calc 的 `RESPONSIBLE_USE.md` 和两仓 `AGENTS.md`，核对分支、工作区、源码和下方回执。不要按 HEAD 重新检出覆盖现场。只拿 Git 提交会缺少五份关键文件。
2. **优先找同一正式服构建的兼容性验收记录。** 请原开发者确认原留存资料的位置、对应客户端身份及通过了哪些验收。旧版测试服导出、SDK 生成成功、模块已安装都不能代替本次实测。
3. **分开查两处阻断和一条独立证据链。** 先查 ASC 的构建不匹配，再查修正观测的读取标记失配；同时确认执行观测是否真的产生候选、候选是否绑定到本击。不要假设修好一个判断就能恢复三项。

| 工作区（相对 Calc 根目录） | 分支与交接时 HEAD | 分工 |
| --- | --- | --- |
| [UETools](../NTE-other/UETools-NTE/) | `codex/shared-v6` · `1e2fe63a` | 原战报开发者负责迁移、修复和离线回归。生产代码限 [src/plugins/combat](../NTE-other/UETools-NTE/src/plugins/combat/)。 |
| Calc（本目录） | `codex/shared-component-preflight` · `b6c79cce` | 集成端负责受保护构建、清单同步、校验和回滚。启动慢及 `-32001: control timeout` 单独跟进，不作为三项缺失的既定原因。 |
| [Analysis](../NTE-other/nte-analysis-core/) | `master` · `82fb34da` | 只读参考协议、旧验收工具与样本，不改计算或补造观测。 |

**边界：** 保留 DPS 原功能和现有改动。不改 DPS、Analysis、采集 Core、Loader、驱动、市场、清理、其他插件或专用验签。不删除保护判断，不绕过权限、验签或游戏保护。未经另行批准不扩大范围、不提交、不推送、不打包、不部署到游戏目录，不操作游戏。若需越界，先说明缺口、涉及文件和理由，等待批准。

## 2. #14 已经证实什么

已核对会话、正式战报、原始记录和实际加载模块。**不要混用早期 #11 的 147 击或旧 DLL 摘要。**

- Combat `6.1.0`，3,825,152 字节，SHA-256：`cd86c5c99d850d64b5a1160a1735c1d5475d2479e903ff1afcd316caeb92d98b`。
- #14 客户端快照 `buildSha256`：`8cc26492f4d76a8cf4761eb8b13f853582b5feb02b86eeaca692a48c1f640657`。这是客户端身份，不是 DLL 哈希。
- 原始文件 SHA-256：`67503e5fe194ac72d7b52bd68612c4b5dbc5983c3fdd8ebbfa171719e764b9be`。接受和写入各 4,253 条，拒绝和部分写入均为 0；另有会话头尾。写入完整不代表生产端产出了所有事实。
- 140 条正式命中均可按攻击键、双方身份与精确命中时间唯一对应原始攻击，结算金额全部一致。旧审计按效果引用只匹配到 109 条，另 31 条是缺该引用的反应结算，不等于丢击。**命中对应成功也不等于执行身份绑定成功。**

| 问题 | 现场证据 | 接手判断 |
| --- | --- | --- |
| 实时 Buff | `install_state=1`、`initial_state_complete=false`、`build_mismatch / timestamp_and_image_size`。只有 5 条 `initial_presence`，实际通知 0 条。 | 时间戳和映像大小均与旧校验条件不同。292 份快照、584 条差分以及 32 条 `effect_apply` 不能充当实际 Buff 通知。 |
| 逐击实际修正 | `executionReady=true`、`executionInstalled=true`，但 `modifierReady=false`、`collectionEnabled=false`、`detailedSamplingEnabled=true`、`installState=1`。 | 551 条原始攻击、140 条原始结算和 140 条正式命中的 `executionId`、`executionEvidence` 均为空。不能只查 Calc 保存；执行入口已安装也不证明实际触发或绑定。 |
| 公式实际读取 | `modifier_callers_or_attack_path_unavailable / read_marker / no_matching_target`。正式字段投影审计 140 条，配对 0 条，均为 `no_bound_attack_read`。 | 当前规则未识别出匹配项，不等于目标不存在。现有排错无法证明当前版本的实际读取关系，也不能用缓存、面板或 Analysis 推算代替。 |

旧 UETools 相邻完整快照比较：285 个区间中 185 个不一致；Analysis 从基线重放：291 个检查点中 277 个不一致。两者口径不同，不能相加或换算成丢失事件数。

## 3. 迁移对照与尚缺资料

- 正式服参考 `origin/ternary-chen`（`0595096d`）。`9db35a9b` 更新 SDK 后，`a93aee7e`、`5f072154` 另行调整 ASC；`9c385c2d` 单独适配公式及修正观测。看该分支的 `docs/combat_capture_service.md:173–181`、`docs/native_execution_probe.md:159–180` 和 `sdk/source.json`。原记录将 SDK 生成与实机验收分开。
- 测试服参考 `origin/ternary-chen-test-server`（`e85361e2`）。`8cf66d63` 涉及的五个公式属性已在工作区覆盖；当前公式头文件与正式服 `9c385c2d` 归一化后相同。不要重复迁移或把测试服归档当正式服凭据。
- 11 月 29 日 `9678880c`、12 月 9 日 `65cf012d` 及 V6 当前 HEAD 的提交树均不含下列五份文件。**它们在本机是未跟踪文件，但确实进入了上一轮构建输入，四份 CPP 在编译日志中均有记录。** 能确认的是 SDK 更新提交没有覆盖这些文件，而不是漏编，也不能断言哪项新增判断一定有错。

| 查看位置（相对 UETools 的 `src/plugins/combat/`） | 核对重点 |
| --- | --- |
| `combat_asc_observer.cpp` | 区分兼容性前置拒绝、安装结果、真实通知和初始基线。 |
| `combat_observer_layout.cpp`、`combat_modifier_observer.cpp` | 区分执行就绪与修正就绪，确认正常战报是否产生实际应用事实。 |
| `combat_xiaozhen_execution_probe.cpp`、`combat_formula_observation.h` | 分开核对执行候选、身份一致性和公式实际读取，不把无观测解释为零。 |

现有 `combat_attack_chain.cpp`、`combat_report.cpp` 已补充来源关联失败和原始执行字段的排错记录；序列化通过不代表采集恢复。排错开关只能决定是否保存原始文件，不应决定正常战报是否采集事实。

**归档缺口：** 旧记录中的 SDK 归档根、`test_20261124_173612`、SDK 验收目录、解包审计目录在本机均返回 Windows 错误 3（路径不存在）。10 月正式服记录只找到来源摘要。精确旧路径见本地核查记录。若缺同构建资料，请回报缺哪项、旧记录能否补足及最小验证需求，不反复构建猜测版或要求用户重复打同样的战报。

## 4. 验收和交付

### 原战报开发者交回

- [ ] 提供最小源码差异、涉及的未跟踪文件、依据、离线命令和结果；每项说明是未产生、未关联还是传递丢失。保留原始值和失败原因。
- [ ] 覆盖真实零值、缺失、身份不匹配、重复或冲突执行、跨会话隔离、通知漏失、排错开启和关闭两种状态及 DPS 原功能。真实零值保留为零；未知保持未知；不把主击证据套给反应或后续分量。
- [ ] 用旧工具做对照。公式审计读取 `event.combat.hits`，不能把原始 journal 直接读出的 0 帧当作 0 命中。#14 是负样本，不应因修复而被改写。没有同版本正样本时列为待实测。

### 集成端统一处理

- [ ] 三项修复就绪后，沿用保护流程，只重建 Combat 一次。本轮用户明确允许 Combat 继续为 `6.1.0`，客户端最低要求保持 `6.1.0`，其他组件版本不变。
- [ ] 仅同步到 `third_party/native-capture/capture/plugins/NTE_PluginCombat.dll`。按最终字节更新 `capture/.nte-shared-market.json` 的 Combat 记录及受影响的 `capture/capture-component.json`、`component-bundle.json`、`capture/SOURCE.md`、`compatibility.json` 和保护回执（均相对 `third_party/native-capture/`）。其余三成员和 Calc 专用签名不变。
- [ ] 核对四成员、包校验、专用签名及两条加载路径的兼容与复用。为新交付保留可运行回滚，在副本验证恢复前后 SHA-256 一致。旧回滚不直接套用。
- [ ] 用户实测时先核对实际加载 DLL、会话和原始记录。分别报告：真实 Buff 通知及与快照的交叉结果；同执行、同接收方的实际修正项；身份稳定、正常返回且有实际读取依据的公式项。给出适用样本数、观察数和缺失原因。未覆盖的场景单列，离线通过不写成实机通过。

## 5. 本地证据索引

| 记录 | 用途 |
| --- | --- |
| [#14 模块、会话和文件对应](output/combat-610-report/verify-14.json) · [SDK 来源及启动时序](output/combat-610-report/sdk-review-14/verification.json) | 核验基线，区分客户端和插件身份。 |
| [上一轮构建输入](../NTE-other/UETools-NTE/out/combat-observation-review/host-inputs.json) · [编译日志](../NTE-other/UETools-NTE/out/combat-observation-review/Combat-build.log) | 防止忽略未跟踪源码。 |
| [归档与提交树核对](../NTE-other/UETools-NTE/out/combat-audits-14/archive-check.json) · [#14 离线结果](../NTE-other/UETools-NTE/out/combat-audits-14/result.json) · [命令与校验](../NTE-other/UETools-NTE/out/combat-audits-14/verification.json) | 查历史证据、审计口径和失败记录。 |
| [只读复核脚本](../NTE-other/UETools-NTE/out/combat-audits-14/audit.py) | 固定绑定 #14 和旧 DLL，需本机原始记录、旧工具链及依赖。替换 DLL 后不能当作新版验收脚本。 |
| [Analysis 通知验收](../NTE-other/nte-analysis-core/analysis-core/docs/modeling/callback-evidence.md) · [采集协议](../NTE-other/nte-analysis-core/docs/NATIVE_CAPTURE_PROTOCOL.md) · [公式审计源码](../NTE-other/nte-analysis-core/analysis-core/examples/audit_formula_capture.rs) | 只读对照历史行为和字段语义。 |

若换机器，请由集成端提供脱敏回执及完整工作区差异；不要外发账号库、原始日志、私有构建或未脱敏记录。
