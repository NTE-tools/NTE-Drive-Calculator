# Calc 与 DPS Toolkit 共用组件

共用的是游戏目录里的四个文件，Calc 随包交付，DPS 市场独立更新。同源不代表文件相同。

| 范围 | 文件 | 依据 |
| --- | --- | --- |
| UETools 共用 | `d3d12.dll`、`plugins/NTE_PluginCombat.dll`、`plugins/NTE_PluginUser.dll`、`plugins/NTE_PluginTraining.dll` | 随包清单记录的路径、大小与 SHA-256 |
| 旧六件布局专用 | `plugins/NTE_PluginHUD.dll`、`plugins/NTE_PluginPerformance.dll` | `.nte-calc-plugins.json`，两条独立签名，不进入 DPS 交付 |
| 随 Calc 安装 | 采集 `nte-core.exe`、计算 `nte-analysis-core.exe` 和 Loader 程序 | 各自随包校验；不是共用件 |

四件交付不再读写游戏目录共用清单，不新增签名或证书。Calc 的 `toolkit_profile` 绑定 `capture-component.json`，保留来源、许可、四份保护回执与随包完整性校验。旧六件包仍按原签名策略验证，不允许新旧混装。

当前 Calc 四件版支持按需保存战报原始证据，默认不写入；以实际握手中的 `combat.raw_evidence.v1` 为准。
开关、归档和旧组件回退见[原生逐击证据与分析优先级](../integrations.md#原生逐击证据与分析优先级)。细分性能追踪仍不提供。

旧六件套不能直接覆盖降级。请先退出游戏，按原有归属核验并清理已确认的旧套件再切换；只移除两个专用 DLL 不足以完成切换，未知文件不自动处理。

HUD 和性能悬浮窗由 Combat 提供，帧数据由 Calc 的 PresentMon 采集。细分性能采样单独协商，不把帧间隔或 RPC 往返时间作为插件内部耗时。普通采集沿用 `serve-native` 握手，不增加宿主控制命令。

## V6 组件版本

使用 UETools 主线构建产物，不要求额外版本资源。摘要只能判断文件是否相同，不能判断哪一份更新。

## 检测和部署

- D3D12 和 Loader 逐件比对随包文件；已加载的 Loader 副本还须匹配当前进程和完整成员集合，不接管对方工作区。
- 游戏保持运行、Calc 重开且没有持有 Loader 时，按本场实载副本重新核验，不凭上次的工作区记录放行。检测中断、模块清单变化或通道暂未就绪时等待下一轮；仅在组件匹配、同一游戏通道和握手能力核实后，按原有自动同步授权恢复。自动部署故障仍阻止写入，清理待办仍阻止复用。
- 相同则复用，缺件补齐。仅同路径已登记旧摘要（`upgrade_from`）可进入升级确认；存在 DPS 回执 `.nte-proxy.json` 时，仍允许按已登记旧摘要原地升级上述四个共用文件，但不得修改 `.nte-proxy.json` 及 DPS 目录中的其他插件或配置（后续同版本通过共用市场发布后，DPS 更新时会自动对齐回执）。未知构建、第三方代理、混装、残留旧旁签和未完成切换均保留现场。
- 写入须游戏关闭、持有目录锁，复核保留文件和原文件摘要。插件先于宿主，失败按现有备份恢复。旧市场声明不再授权写入或删除。清理时只按固定路径与已核验摘要移除本套件的四个共用文件（及已确认归属的旧套件），不删除 `.nte-proxy.json`、`.nte-proxy.lock`、旧市场清单或 DPS 目录中的其他插件与配置；未知构建或混合归属仍保留现场，需人工核对。
- 文件兼容不等于业务可用。连接后仍须协商运行时协议和能力。

## 更新维护

- 在独立目录构建 UETools Release x64 时传入 `/p:NteCalcDefaults=true`，在 `capture-component.json` 的 `buildProperties` 记录布尔值。仅 Calc 随包构建默认关闭人物反虚化、空幕分解多选、多套方案及回放热键。普通 Toolkit 构建保持原有初值。
- 直接使用这次构建的四个最终文件，按[发行映射](../../tools/release/native_component_bundle_build.py)核对来源提交、许可、保护回执、兼容说明、两层清单与实际文件。用隔离宿主从实际文件检查冷启动状态，确认没有偏好时全部默认关闭。
- **每次更新组件及每次推送前**逐项核对角色、路径、大小、SHA-256；替换时将已验证的上一版摘要按原路径保留在 `upgrade_from`。旧签名布局仍走原校验，不混用。
- 四件更新后运行 `python -B -m tools.release.component_history --write`，复核清单差异。该命令校验当前包与 Git 上一版整包，只按原路径继承四件摘要及既有历史，签名套件只整套继承。未提交改动以 HEAD 为基准；提交后以最近一次清单变更的第一父提交为基准。推送前去掉 `--write` 只读检查；发行准备同样检查，缺少基线或历史缺失时停止。
- 用 `python -B tools/quality/run_tests.py full --pattern test_toolkit_four_delivery.py -j 1` 核对发行、复用和迁移，再以 `test_live_loader_reuse.py` 复核 Loader。离线通过不能替代实机验收。
- 采集 Core 的来源以整包里的 `roles.core`、`source_commits.core`、`input_digests.core` 和文件哈希为准。不要用另一个仓库的最新编译输出替代随包记录。
- 两端连接同一游戏时，技能冷却和敌人状态按 DPS 的实际控制状态显示；断开后恢复 Calc 设置。控制权、回执与画面结果需另验，不以文件核对通过推断功能已生效。
