# 离线记忆沙箱

使用 Python 3.12 或更高版本，按[贡献指南](../../CONTRIBUTING.md)安装项目依赖。在仓库根目录一次运行两组测试。

```sh
python -B tests/run_all.py --sandbox
```

完整回归 `python -B tests/run_all.py` 也会通过 `unittest` 自动发现这两组用例。只复查一组时，可直接运行对应文件。

```sh
python -B tests/sandbox/test_memory_injection.py
python -B tests/sandbox/test_sediment.py
```

- **逐轮注入**通过真实 HTTP 客户端向本机 `127.0.0.1` 的临时端口发送三轮模拟请求，核对每轮只有一份记忆，文件变更从下一轮生效。请求正文仅在内存中检查，服务随用例关闭。
- **自动沉淀**用 `httpx.MockTransport` 提供模拟回复，检查文件回执、计划证据、失败与取消、跨进程恢复、归档检索和便携迁移。

测试无需模型密钥，不请求外部模型。每个用例使用独立的临时工作区和应用目录，结束时恢复环境变量并清理测试文件。命令中的 `-B` 可避免生成 Python 字节码缓存。
