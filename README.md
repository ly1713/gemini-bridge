# Gemini Bridge

让支持 MCP 的 Agent 把文本任务交给 Windows 或 macOS 上的 Gemini 桌面应用。项目处于预览阶段，已内置 Windows UIA 驱动和 Mac GeminiDock 源码。仅在同一信任范围内使用，每组用户独立部署。没有用户级数据隔离。

## 让 Agent 安装

[下载源码 ZIP](https://github.com/ly1713/gemini-bridge/archive/refs/heads/main.zip) 或执行 `git clone https://github.com/ly1713/gemini-bridge.git`。当前一体化安装包尚未在全新 Windows 和 Mac 上完成真机验收。下方历史记录对应早期原型。

解压到固定、可写的目录，准备 Python 3.11 或 3.12、可联网安装依赖的环境和已登录的 Gemini 桌面应用。Mac 还需要 Swift 编译器和辅助功能权限。把下面这句话交给有本机终端权限的 Agent。

> 请读取项目中的 AGENTS.md，在当前设备给你自己安装 Gemini Bridge，配置 MCP 和 Skill，检查设备。允许发送一次无敏感信息的随机算术题，核对真实答案。遇到登录、系统授权或旧驱动冲突请停下说明，禁止重复发送。

Windows 在 PowerShell 运行 `py -3.12 install.py install --client codex`。Mac 首次使用先执行 `python3 install.py prepare-mac`，再执行 `python3 install.py install --client codex`。Claude Code 将 codex 改成 claude。安装会创建 .venv 并检查桌面和 MCP，目标 CLI 负责用户级注册，Skill 放入客户端的 skills 目录。不要移动安装目录。其他客户端可用 manual 输出配置。启动客户端时需继承安装时使用的自定义环境变量。

重新加载客户端后调用 gemini_devices。单机安装模式随 MCP 启动 worker，客户端关闭可能中断任务，请保持客户端运行。真实直连验收用 `.venv/bin/python install.py verify`，Windows 使用 `.venv\Scripts\python.exe install.py verify`。会发送一条真实请求，可能消耗额度。只有正确回答才输出 LIVE PASS。离线协议测试用 smoke，不验证桌面。Linux 只能运行网关，多设备配置好环境后可用 `python3 install.py install-gateway --client codex` 注册 stdio 网关，所有设备初装时需空闲。客户端进程必须能读取设备环境变量。

卸载使用 `codex mcp remove gemini-bridge` 或 `claude mcp remove --scope user gemini-bridge`，移除对应技能目录。确认没有在途任务后再删除安装目录。私有状态目录独立保留。

## 手动运行

- 单机使用时，在交互桌面运行一个 `python bridge.py worker`，给 Agent 配置 stdio 命令 `python /absolute/path/api.py mcp`。两个进程使用同一账户和相同的 BRIDGE_STATE。无需网关和网络令牌。
- 多设备使用时，每台运行一个 worker 和一个设备 API。网关负责选设备、记录任务归属、提供 MCP。仅在网关主机给 Agent 配置设备信息。建议使用下文的 HTTP 网关让多个 Agent 共用一个入口。

## 安装

使用 Python 3.11 或 3.12，在仓库根目录创建虚拟环境。Windows PowerShell 用 `.venv\Scripts\Activate.ps1` 激活，macOS 和 Linux 用 `source .venv/bin/activate`。配置客户端时使用虚拟环境的 Python 绝对路径。

```sh
python -m venv .venv
# 激活后执行
python -m pip install -r requirements.txt
python -m unittest
```

纯设备端 worker 和 REST API 本身只依赖标准库。桌面适配器另有依赖。

- Windows 使用自带 gemini_driver.py，仅识别一个可见的 Gemini.exe 聊天窗口，依赖 UIA 的 ql-editor、ValuePattern 和 InvokePattern。界面升级可能导致识别失败，操作可能抢前台。兼容旧驱动的可选变量为 BRIDGE_WIN_DRIVER。
- Mac 使用 [GeminiDock 源码](vendor/geminidock/SOURCE)，保留 [MIT 许可](vendor/geminidock/LICENSE)。可用 GEMINIDOCK 覆盖。BRIDGE_PROJECT 指向专用授权目录，默认 ~/.gemini-bridge/workspace。可选 BRIDGE_DOCK_CONV_ID 固定会话，会沿用历史。父目录授权不因选择子目录而缩小。
- 同一桌面只允许一个驱动操作。不要同时运行旧服务。首次使用先通过 CLI 提交无敏感信息的简单问题，确认桌面权限、任务归属与回答。心跳只能确认 worker 最近轮询过。

## 多设备配置

每个设备和网关分别运行 `python -c "import secrets; print(secrets.token_urlsafe(32))"` 生成独立令牌。通过系统密钥管理器或进程环境注入，避免写进仓库、日志或命令历史。

1. 在每台设备的两个终端分别启动 `python bridge.py worker` 与 `python api.py http`。后一个进程需要 BRIDGE_TOKEN。两者共用本机私有状态目录。设备 API 仅监听 127.0.0.1 的 8793 端口。
2. 在网关主机为远程设备建立 SSH 转发，替换下面的 SSH 别名。网关本机的设备可以直接配置 8793。每条隧道保持运行。

```sh
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18793:127.0.0.1:8793 windows-host
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:28793:127.0.0.1:8793 mac-host
```

3. 网关环境变量如下。设备名以小写英文字母开头，可含数字和下划线，最多 32 字符，保留 auto。

| 变量 | 示例或含义 |
|---|---|
| BRIDGE_DEVICES | `{"win":18793,"mac":28793}` |
| BRIDGE_TOKEN_WIN | Windows 设备的 BRIDGE_TOKEN |
| BRIDGE_TOKEN_MAC | Mac 设备的 BRIDGE_TOKEN |
| BRIDGE_GATEWAY_TOKEN | 独立网关令牌，仅 HTTP 模式需要 |
| BRIDGE_STATE | 持久化私有目录，默认 ~/.gemini-bridge |

4. 启动 `python gateway.py http`。Agent 使用 Streamable HTTP 地址 `http://127.0.0.1:8794/mcp`，请求头 Authorization 使用 Bearer 加空格和网关令牌。异机 Agent 先运行 `ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:8794:127.0.0.1:8794 gateway-host`。拒绝带 Origin 的浏览器请求。不要公开端口。也可在网关主机用 `python /absolute/path/gateway.py stdio`，由客户端注入设备环境变量。

Codex 配置示例，启动客户端前注入 BRIDGE_GATEWAY_TOKEN。

```toml
[mcp_servers.gemini-bridge]
url = "http://127.0.0.1:8794/mcp"
bearer_token_env_var = "BRIDGE_GATEWAY_TOKEN"
```

5. 可选复制 [Skill 目录](skills/gemini-bridge/) 到客户端技能目录，例如 ~/.agents/skills/gemini-bridge。重新加载后先调用 gemini_devices，再用 gemini_ask_tool 提交文本，最后用 gemini_task_status 查结果。gemini_task_cancel 仅能取消 queued，返回 cancelled 才表示成功。

## 调度和恢复

网关默认后台提交。参数示例为 `{"prompt":"计算 23 × 7","device":"auto","timeout_s":600,"background":true,"request_id":"<每个新任务生成独立 UUID>"}`。本机 api.py mcp 不传 device，默认同步等待。超时范围 5–3600 秒，包含排队。同步等待最多约 120 秒。auto 从空闲 worker 中选择队列最短的设备，同长度按名称排序。指定设备不可用会报错。状态 busy、blocked、offline、unreachable 分别表示在途、待核实、心跳过期、接口不可达或鉴权失败。

同一网关状态目录下同一 UUID 固定设备和请求参数。派发前先持久化归属，重复调用只查询。崩溃可能发生在记录后、发出前。遇到 unknown 或 uncertain 请先检查原设备和任务，禁止自动重发。不要删除路由库或将设备别名改指其他设备。确认桌面任务已结束且已核对结果后，设备管理员可执行 `python bridge.py release <task_id>` 放弃 uncertain 记录。

任务、回答、任务书均可能明文落盘。使用专用账户，限制目录访问，按需清理。任务会提交给 Gemini，调用者需有数据分享授权。网关只接收文本，不支持附件、任意历史会话选择或强停桌面。

## 本地排查

CLI 支持 `python bridge.py submit "问题"` 和 `python bridge.py status <task_id>`。设备 HTTP 使用 X-Gemini-Win-Token 请求头，提供 GET /health、POST /ask、GET /tasks/<task_id>、POST /cancel/<task_id>。可选运行 `python check_hosts.py <ssh-alias> --python python3` 在指定可信设备运行隔离夹具。单元测试不调用 Gemini。

## 2026-12-29 隔离验收

Windows 使用交互任务和原驱动的控件查找。空编辑器的 ql-blank 和“问问 Gemini”占位符会同时存在。实际发送 36+59 收到 95。回环 HTTP 重复提交同一 UUID 两次均返回 202，同一任务 GET 返回 200，18×7 收到 126，队列无剩余。独立探针确认新建会话和单独 SetValue 均能让 Gemini 成为前台窗口，不能保障后台操作。未测试锁屏、长任务、真实 MCP 及审批。
Mac 在 临时目录 基于 GeminiDock e0f7c71e9387062ebeb22c651f088eb21c1ef572 编译，check 通过，connect-folder 返回 13，workspace 未获 Gemini 目录授权，未发任务。已禁用自动重启并验证 brief.md 副本对应任务。

## Mac 专用会话实测（2026-12-29）

将 BRIDGE_PROJECT 指向已连接父目录下的专用临时子目录，先用独立 GEMINI_APP_RUN_STATE_DIR 预建一个槽位，设置 BRIDGE_DOCK_CONV_ID 为该会话 ID。设置后每次调用使用 --conv-id，保留该会话历史，仅适用于相同信任范围的任务。未设置时走 GeminiDock 默认选择。子目录只限定任务路径，Gemini 仍有父目录权限。

- 20261229-170439 经 worker 返回 4503（237 × 19）。
- 20261229-170520 经 HTTP 同一 UUID 两次 POST 返回 202，数据库仅一行，GET 返回 200 和 223（312 − 89），耗时 28.5 秒。
- 两份独立 result.md 均以 DONE 结束，Dock 两个任务均为 done 且使用指定会话。派发期间约每 0.5 秒采样前台应用，两次均未观察到变化。未覆盖初始化、瞬时变化、审批或长任务。
- 验收后已移出测试目录，没有注册常驻服务。
