# Gemini Bridge 安装与验收

用户要求安装时，从解压后的固定目录执行。禁止直接运行来源不明的虚拟环境。使用 Python 3.11 或 3.12，先核实系统和目标客户端。不要读取或打印密钥，不接管旧服务或修改其他 MCP 项。

1. 本机有 Gemini 桌面应用用单机模式。请用户自行登录、解锁桌面、保留一个空聊天窗口。先检查是否已有其他驱动操作此窗口。Windows 用 py -3.12，macOS 用 python3。下文 python 代表选定的解释器。
2. Mac 先确认可用 swiftc。允许连接专用目录和创建专用会话时执行 python install.py prepare-mac。系统要求辅助功能或目录授权时由用户完成，只授权专用 workspace。禁止自动确认。若缺少依赖先运行 python install.py install 建环境，再用环境内 Python 执行 prepare-mac。
3. 执行 python install.py install --client codex 或 --client claude。其他客户端用 --client manual，将输出的 MCP 单项合并进用户指定配置并安装 skills/gemini-bridge。多机或 Linux 按 README 准备设备 API、隧道及环境变量，再用 install-gateway 替代 install。不要将密钥放入命令参数。
4. 使用 .venv/bin/python 或 Windows 的 .venv\Scripts\python.exe 执行 install.py doctor 排查桌面问题。smoke 只检查隔离工具协议。失败时定位依赖、权限、窗口和会话，修复后复查。禁止用测试夹具冒充真实调用。
5. 重新加载目标客户端，实际列出四个工具并调用 gemini_devices。检查目标设备 idle 且 queued 为零。用户明确授权真实测试后，优先通过目标客户端用 gemini_ask_tool 发一次随机两数相乘，保留 UUID，轮询 gemini_task_status 并独立核算结果。若目标客户端尚未重载，可用环境内 Python 执行 install.py verify 做单机直连验收，不能将它计为客户端验收。两种方式选一种，禁止自动重复发送。多机逐台指定 device 验证。
6. 报告安装、注册、客户端发现、设备、真实答案各项证据。未知结果查原任务，不自动 release 或换机。缺少真实授权时标为未实测。卸载只移除本项目注册和匹配的 Skill，保留任务数据。
