# 本方受限插件宿主

本页定义 Calc 的本方 DLL 职责及生命周期；文件角色、保护元数据及部署布局的唯一事实源是[游戏组件整包](game-component-bundle.md)。当前工作区已接入构建并核验过的 v3 随附包；随附文件与游戏实际驻留映像仍须分别判断。

## 宿主与插件边界

| 文件 | 产品职责 | 停止及依赖 |
| --- | --- | --- |
| d3d12.dll | 常驻代理、签名、插件生命周期、公共 Hook／服务／SDK 与计时 | 游戏进程期间常驻；更新宿主需要游戏退出 |
| NTE_PluginUser.dll | 背包、角色读取与变化观察，装备执行 | Combat 的必需 provider；先停止消费者，后停止读取和执行任务 |
| NTE_PluginCombat.dll | 原始战斗／Buff／队伍环境、战报、现有采集管道与控制适配 | 依赖 User；有效连接或断线收尾期间拒绝更新 |
| NTE_PluginTraining.dll | 训练和轮盘 | 与显示、战报的启停分开处理 |
| NTE_PluginHUD.dll | 冷却、敌人状态及性能显示，PostRender 与原生资源 | 通过宿主借用服务控制；禁止新调用后等待在途调用和游戏线程资源排空，再卸载 |
| NTE_PluginPerformance.dll | 有界服务耗时诊断会话、后台汇总和输出 | 默认不采样；停止生产、排空队列与线程后才卸载 |

User 内继续区分 Inventory、Character、Equipment；Combat 内继续区分 Events、Buff、Context。模块独立不要求额外产生 DLL。尚未实现的第三方信任或其他 DLL 不加入加载名单。具体源码由 UETools 维护。

HUD 显示与战报 writer 分别管理：关闭展示不停止战报、同步或独立诊断记录；卸载 HUD 不移除其他消费者使用的公共 ProcessEvent。数据缺失仍显示未知，不能通过拆分补造来源。

Calc 的显示控制仍经采集 Core 和 Combat 管道转交 `nte.hud.control.v1`，管道尚未独立到宿主。缺 HUD 时握手不声明对应显示能力，调用返回 `hud_plugin_unavailable`。这项独立卸载契约不能解释为 Combat 消失后仍有 Calc 显示控制通道。

## 当前工作区随附包

组件归属、两份清单、版本选择和显示控制优先级见[共用组件](shared-components.md)。按[V6 组件版本](shared-components.md#v6-组件版本)复核各自最低要求，以实际随附整包和逐件清单为准，不以当前源码目录的同名文件推断已部署版本。保护回执、签名和实机验收分别核对。

## 正式版更新

Calc 按正式版整包更新，并在游戏完全退出后部署组件。常驻宿主核对共用件各自的文件摘要和 Calc 专用件的逐件签名；用户界面不更新正在运行的插件。DLL 已加载、握手成功、能力声明与业务就绪分别判断。
