# Calc 与 DPS Toolkit 共用组件

共用的是同一游戏目录里的四个文件，不是两个客户端、两个安装包或整套插件。Calc 仍随正式版交付，DPS 的市场独立更新。只有组件的接口或最低要求发生变化时，才需要判断另一端是否仍可使用。

| 范围 | 文件 | 依据 |
| --- | --- | --- |
| UETools 共用 | `d3d12.dll`、`plugins/NTE_PluginCombat.dll`、`plugins/NTE_PluginUser.dll`、`plugins/NTE_PluginTraining.dll` | `.nte-shared-market.json`，四条独立版本与哈希记录 |
| 旧六件布局专用 | `plugins/NTE_PluginHUD.dll`、`plugins/NTE_PluginPerformance.dll` | `.nte-calc-plugins.json`，两条独立签名，不进入 DPS 交付 |
| 随 Calc 安装 | 采集 `nte-core.exe`、计算 `nte-analysis-core.exe` 和 Loader 程序 | 各自随包校验；不是共用件，也不参与上述版本比较 |

四件 Toolkit 交付仍使用同一份共用清单。Calc 的整包以 `toolkit_profile` 角色绑定 `capture-component.json`，并校验 `toolkit-shared-v1` 策略、四份构建保护回执摘要、随包来源和许可；缺少专用件不是识别四件包的依据。旧六件包仍按原签名策略验证，不允许新旧混装。旧六件套声明过的原始排错和细分性能追踪不在当前四件 Release 中，不能直接覆盖降级。请先退出游戏，按原有归属核验并清理已确认的旧套件再切换；只移除两个专用 DLL 不足以完成切换，未知文件不自动处理。

HUD 和性能悬浮窗由 Combat 提供，帧数据由 Calc 的 PresentMon 采集。细分性能采样单独协商，不把帧间隔或 RPC 往返时间作为插件内部耗时。普通采集沿用 `serve-native` 握手，不增加宿主控制命令。

## V6 组件版本

每个 DLL 在自己的清单记录中使用 `6.正式序号.开发序号`，前缀 `6` 表示 V6。两个序号按数字比较，初始基线为 `6.1.0`。

- 本地开发：只加最后一位，例如 `6.1.0 → 6.1.1 → 6.1.2`。
- 正式发布：中间一位加一，最后一位归零，例如 `6.1.2 → 6.2.0`。下次开发从 `6.2.1` 开始。
- 只递增有变化的 DLL，其他成员沿用原记录。最低版本表示客户端必须具备的版本，不跟随每次构建抬高。

共用件逐件计数，旧专用件的版本不计入四件布局。旧 `6.0.0-calc-test.*` 低于初始基线，不沿用日期或末尾的测试序号。Calc 客户端、Core 和 Loader 各自版本不变。

## 检测和部署

1. 先核对 [随附整包](game-component-bundle.md) 的文件身份。D3D12 检查游戏目录，Loader 检查自己的运行目录；二者不是同一处安装。
2. 共用件不再额外签名；只有专用件逐件使用发布者公钥验签。每份记录绑定固定路径、版本、接口、能力、来源提交、大小和 SHA-256。只将文件与**它自己的清单记录**比较，不要求与 Calc 随附文件哈希相同。Calc 发行校验和 DPS 市场签名保持不变。文件与本地记录一致不证明来源，二者同时被改写时单靠哈希无法识别。
3. 四件布局使用 [Toolkit 下限](../../src/integrations/components/native_plugin_bundle.py) 中的 TOOLKIT_MINIMUMS。旧布局按 [分件规则](../../src/integrations/components/_component_records.py) 中的 `MIN_SHARED_VERSIONS` 和 `MIN_PRIVATE_VERSIONS` 分别比较。版本按 SemVer 排序，不以构建元数据或某个组件的最高版本代替其他组件的版本。能力和接口也必须满足。不接受历史整套证明或带旧签名的共用记录。
4. 共用件达标就保留，缺失则补齐，过旧则按现有升级引导确认。写入时只组合实际选中文件的记录原文，不丢失已核验的能力。若现有 Combat 达标、User 过旧，只更新 User 及相应清单，不替换 Combat。
5. 旧六件布局的专用件独立判断。手动部署以随包版本为准，已相同的字节无需重写。共用件可复用不等于专用件已准备好。未核验文件、签名失败、清单与实际文件冲突或更新未完成时保留现场；用户确认不是跳过校验。
6. 清理不靠扫描另一个客户端判断共享关系。清理共用件后，另一端可能需要重新部署。只剩有效清单不代表文件仍在；重新部署按缺件处理。清理范围和失败处理见[清理契约](game-component-bundle.md#清理与待处理)。

## 更新维护

- 按[版本规则](#v6-组件版本)更新变化成员的版本、最终大小及 SHA-256，专用件另需签名，保留其余记录。若当前 Calc 必须依赖该修复，同步提高对应下限；普通可选更新不把其他组件一起抬高。
- [组件记录工具](../../tools/release/component_records.py) 处理声明与组装，[发行映射](../../tools/release/native_component_bundle_build.py) 处理交付。复核共用清单（旧六件布局另核专用清单）、`capture-component.json`、`component-bundle.json`、`compatibility.json`、来源说明和受影响的构建回执。新包用 `shared_manifest` 角色指向宿主旁的共用清单，不交付或要求三份旧共用插件 .sig；正式旧包只按前驱集合核对文件摘要（含旧旁签），用于升级覆盖，不用于运行。
- 采集 Core 的来源以整包里的 `roles.core`、`source_commits.core`、`input_digests.core` 和文件哈希为准。不要用另一个仓库的最新编译输出替代随包记录。
- 两端连接同一游戏时，技能冷却和敌人状态按 DPS 的实际控制状态显示；断开后恢复 Calc 设置。控制权、回执与画面结果需另验，不以文件核对通过推断功能已生效。
