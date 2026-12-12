# 待发布改动

本 Fork 基于[上游 v0.11.1](archive/releases/release-0.11.1.md)。以下变化已进入本仓库源码。

- [记忆与助手](../README-PORTABLE.md#记忆)支持工作区内查找、纠正、归档和备份记忆，按会话控制读写、设置角色和长期目标。
- [桌面设置](../README-PORTABLE.md#桌面设置与生效时间)支持中文搜索和独立模型预设。切换连接时旧诊断会清空，预设不含密钥。
- [CLI 与全屏终端](user/cli-interaction.md)按工作区恢复会话。启用自动保存后，重启可查看待发队列，再决定是否继续。
- [Windows 便携版](../README-PORTABLE.md)包含 Python、Electron 和 MinGit，可从源码构建。
