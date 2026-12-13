# Calc 与 DPS Toolkit 共用组件

共用的是同一游戏目录里的四个文件，不是两个客户端、两个安装包或整套插件。Calc 仍随正式版交付，DPS 的市场独立更新。只有组件的接口或最低要求发生变化时，才需要判断另一端是否仍可使用。

| 范围 | 文件 | 依据 |
| --- | --- | --- |
| UETools 共用 | `d3d12.dll`、`plugins/NTE_PluginCombat.dll`、`plugins/NTE_PluginUser.dll`、`plugins/NTE_PluginTraining.dll` | 各自的 PE 版本资源，随包文件另验整包 SHA-256 |
| 旧六件布局专用 | `plugins/NTE_PluginHUD.dll`、`plugins/NTE_PluginPerformance.dll` | `.nte-calc-plugins.json`，两条独立签名，不进入 DPS 交付 |
| 随 Calc 安装 | 采集 `nte-core.exe`、计算 `nte-analysis-core.exe` 和 Loader 程序 | 各自随包校验；不是共用件，也不参与上述版本比较 |

四件交付不再读写游戏目录共用清单，不新增签名或证书。Calc 的 `toolkit_profile` 绑定 `capture-component.json`，保留来源、许可、四份保护回执与随包完整性校验。旧六件包仍按原签名策略验证，不允许新旧混装。旧六件套声明过的原始排错和细分性能追踪不在当前四件 Release 中，不能直接覆盖降级。请先退出游戏，按原有归属核验并清理已确认的旧套件再切换；只移除两个专用 DLL 不足以完成切换，未知文件不自动处理。

HUD 和性能悬浮窗由 Combat 提供，帧数据由 Calc 的 PresentMon 采集。细分性能采样单独协商，不把帧间隔或 RPC 往返时间作为插件内部耗时。普通采集沿用 `serve-native` 握手，不增加宿主控制命令。

## V6 组件版本

每个 DLL 在 UETools 的 `build/toolkit_version.rc` 分别维护 `6.正式序号.开发序号.0`。正式发布递增中段并归零开发序号；本地改动只递增对应成员末段。不同功能不得复用版本号；同号不同字节不会自动互相覆盖。

## 检测和部署

- D3D12 和 Loader 使用相同的四个固定路径。读中性版本资源，不执行 DLL；校对 x64 DLL、`ProductName=NTE-UETools`、`InternalName` 与文件名、固定版本与版本文本。只判断组件位置与 ABI，不证明发布者，也不能排除资源完整但正文已损坏的文件。
- 自动检测按 `TOOLKIT_MINIMUMS` 逐件判断。满足要求的复用；缺件只补缺口；可识别但过旧的组件等待确认。显式部署可更新到随包较新版本，不回退。旧无标准资源的四件只按已核实的历史摘要迁移；不认旧宿主另一产品线的版本号。第三方代理、混装、残留旧旁签、未完成切换均保留现场。
- 写入须游戏关闭、持有目录锁，复核保留文件和原文件摘要。插件先于宿主，失败按现有备份恢复。旧市场声明不再授权写入或删除。发现 DPS 回执时，Calc 不清理该游戏目录；复用不取得对方文件的清理权。混合归属需先人工核对。
- 文件兼容不等于业务可用。连接后仍须协商运行时协议和能力。

## 更新维护

- UETools Release x64 构建后用 `python tools/package_toolkit.py --verify-only` 检查最终版本与保护回执。按[发行映射](../../tools/release/native_component_bundle_build.py)同步变化的 DLL、`capture-component.json`、`component-bundle.json`、`compatibility.json`、来源说明与保护摘要。只有客户端确实依赖修复时才提高相应下限。
- 采集 Core 的来源以整包里的 `roles.core`、`source_commits.core`、`input_digests.core` 和文件哈希为准。不要用另一个仓库的最新编译输出替代随包记录。
- 两端连接同一游戏时，技能冷却和敌人状态按 DPS 的实际控制状态显示；断开后恢复 Calc 设置。控制权、回执与画面结果需另验，不以文件核对通过推断功能已生效。
