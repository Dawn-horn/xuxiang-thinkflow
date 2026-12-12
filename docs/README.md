# ThinkFlow 文档

这里是 [Dawn-horn 维护的 Fork](../README.md)。首次运行可从源码启动，或按 [Windows 便携版说明](../README-PORTABLE.md)构建。上游的安装包、npm 版本和评测记录对应各自的发布提交。

## 使用本 Fork

| 任务 | 从这里开始 |
|---|---|
| 初次连接模型、切换预设、管理记忆和角色 | [桌面设置](../README-PORTABLE.md#桌面设置与生效时间) · [记忆](../README-PORTABLE.md#记忆) · [长期目标与角色](../README-PORTABLE.md#长期目标与角色) |
| 管理会话、文件和待发任务 | [桌面指南](user/desktop.md) · [CLI 与全屏终端](user/cli-interaction.md) |
| 调整参数或接入 Python 应用 | [配置与嵌入](user/configuration.md) · [本地插件](development/plugins.md) |

## 开发与维护

- 定位改动先看[代码地图](代码地图.md)。[当前接力](当前接力.md)、[待办](待办.md)和[待发布改动](unreleased.md)分别记录进展、开放事项和面向用户的变化。
- [贡献与验证](../CONTRIBUTING.md) · [桌面开发](../desktop/README.md) · [仓库管理](repository-management.md)
- [总体设计](../DESIGN.md) · [工具协议](../PROTOCOL.md) · [流式执行原理](architecture/predictable-tool-calls.md) · [命令队列](architecture/command-execution-queue.md) · [上下文与压缩](architecture/long-context-20261110.md)

## 上游与历史资料

[发布说明](archive/releases/)中可查 [v0.11.1 基线](archive/releases/release-0.11.1.md)。复核早期结论时按日期查阅[基准报告](archive/benchmarks/)、[历次接力](archive/handoffs/)、[研究](research/)、[审查记录](reviews/)和[验证材料](evidence/)。

追溯技术选型可从[早期能力地图](architecture/harness-roadmap.md)、[同类工具参照](architecture/harness-direction-20261110.md)和[执行效率接力](archive/handoffs/efficiency-handoff.md)开始。
