# Gemini Bridge

让支持 MCP 的 Agent 把文本任务交给 Windows 或 macOS 上的 Gemini 桌面应用。项目处于预览阶段，已内置 Windows UIA 驱动和 Mac GeminiDock 源码。仅在同一信任范围内使用，每组用户独立部署。没有用户级数据隔离。

> **安装前请注意**：Windows 和 Mac 默认自动批准支持的 Gemini 任务执行请求，优先选择“在此对话中允许”，可能包括联网执行代码。请使用独立测试目录，避免接入含密钥的项目。关闭方法见下文“Windows 和 Mac 项目任务自动审批”。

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

任务、回答、任务书均可能明文落盘。使用专用账户，限制目录访问，按需清理。任务会提交给 Gemini，调用者需有数据分享授权。网关接收文字任务，不支持附件、任意历史会话选择或强停桌面。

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

## 项目任务（实验性）

在执行设备私有状态目录下建立 projects.json，例如 Windows 上的 `%USERPROFILE%\.gemini-bridge\projects.json`。只登记允许该组调用者访问的专用目录。目录由设备所有者预先在 Gemini 中授权，桥接程序不会自动通过授权提示。

```json
{"demo":"D:\\Projects\\demo"}
```

也可设置 BRIDGE_PROJECT，对应别名 default。设备 API 和 worker 必须使用相同配置。先停止旧版空闲 worker，再同步升级所有入口和 worker，禁止混用旧 worker。所有有调用权限的人都能使用登记项目，目录映射不提供系统沙箱。避免在项目中存放密钥。

调用 gemini_devices 检查 workspaces。示例为网关参数，单机 MCP 去掉 device。

```json
{"device":"win","mode":"task","workspace":"demo","prompt":"为求和函数补充单元测试","background":true,"timeout_s":900}
```

- auto 沿用旧版行为，不能保证项目绑定。chat 要求 Windows 确认对话模式。开发使用 task。未传 cwd 且手动指定别名时，网关还需要指定设备。
- Windows 使用可访问性控件检查任务选中状态和完整目录，尝试从菜单选取已关联目录。路径不可读、只有末级名称或权限未确认时请检查界面，不会自动授权。任务书和交付文件位于项目 .gemini-task/任务编号/ 下。结果要求任务编号、完成摘要和末行 DONE，同时核对聊天中的编号。完成后仍需独立检查代码和测试。
- Windows 续问传 session 为上次成功的任务编号，需原会话仍在前台且能验证模式和目录。Mac 传专用 GeminiDock 会话编号，须对应同一挂载点，项目模式要求目录精确挂载。会话参数不能跨设备通用。
- rejected 表示发送前拒绝，检查目录、模式和残留草稿。uncertain 或 unknown 时核对原会话，禁止自动重发。Windows 任务控件兼容性尚待真机验收。

### Windows 真机注意事项

首次使用请在 Gemini 的任务页展开文件夹菜单，通过“添加新文件夹”选择已授权项目。再次使用时，驱动从菜单读取选中项的路径（包括以 ~ 展示的用户目录），同名目录无法通过完整路径校验。续问页可能隐藏模式按钮，此时校验当前会话的上次任务标记及所选目录。

首次注册 Codex 时安装器会传递显式设置的 BRIDGE_STATE 和 BRIDGE_PROJECT。已注册的客户端需核对 MCP 配置中的环境变量，不能假定 Codex 继承终端环境。请先确认 gemini_devices 列出了目标项目。

若 Windows 文件已交付但状态为 uncertain，先人工确认任务已结束，保留原会话和空输入框。在同一状态目录运行 `python bridge.py reconcile <task_id>` 可重新核对目录、聊天标记、原任务书和结果，不会重发。结果首行只接受准确的任务编号或带“任务编号 ”前缀的同一编号，末行必须为 DONE。

### Windows 和 Mac 项目任务自动审批

**全新安装和升级后默认开启**，仅在可信、隔离的执行账户使用。要关闭，在设备的 BRIDGE_STATE 目录创建 approval-policy.json，内容为 `{"auto_approve_tasks":false}`。删除此文件恢复默认开启。无效配置按关闭处理。Mac 在任务启动时读取配置。该设置覆盖所有可访问此 worker 的调用者。它允许当前 task 模式任务在 Gemini 内自动批准执行请求，包括远程联网运行代码。不要给该实例接入含凭据或不允许外传的项目。不会操作 Windows 系统权限或登录对话框。

gemini_devices 返回 auto_approve_tasks。优先选择“在此对话中允许”，没有该选项时依次尝试“允许一次”和“允许”。会话授权可能延续到后续任务，关闭自动审批不会撤销 Gemini 已记住的权限。Windows 任务状态的 approval_clicks 是已调用按钮次数，不代表任务成功。无法确认所属任务的按钮不会点击。仍须检查最终交付结果。

## 跟随当前项目

更新 Skill 并重新加载客户端。项目任务中，Skill 指示 Agent 每次从本会话取得当前工作树根目录，自动传入 `cwd`。如果省略 cwd 和 workspace，task 模式会向支持 MCP Roots 的客户端查询本次工作区。多个根、没有根或未授权时停止，不使用服务进程的工作目录。普通聊天不主动附带路径。手动传 workspace 仍可按旧方式调用。

- 同机使用 projects.json 登记的目录会自动匹配。也可在 BRIDGE_STATE 下创建 project-roots.json，例如 `["D:\\Dev"]`，一次允许该目录的直接子项目。仅选择可信的专用父目录，禁止使用主目录和盘符根目录。所有有权调用该实例的客户端都能访问这些项目。首次关联仍需在 Gemini 内选择目录。
- 跨设备在网关 BRIDGE_STATE 下创建 project-map.json，例如 `[{"source":"/work/shop","device":"win","workspace":"shop-win"}]`。目标机 projects.json 中需登记 shop-win。只匹配完整来源目录，网关转发别名，不将调用方目录发送至设备。映射不会复制文件或校验 Git 版本，写入前请核对目标工作树。
- 目录来自客户端声明，用于匹配，不能作为身份认证。自动审批实例建议仅登记独立项目。使用命令行或自定义 MCP 客户端时，可传 `{"mode":"task","cwd":"/work/shop","prompt":"检查测试覆盖","background":true}`。

## 局域网自动连接（SSH 配对）

同一个可信用户组使用一个网关。设备端需有已登录的 Gemini、项目依赖和可用的 SSH 登录。网关与设备都使用本项目，设备安装在本地私有目录。不要把解释器、状态目录或常驻脚本放在其他人可写的共享盘上。不要让多个桥接进程同时驱动一个桌面。

1. 在 Windows 或 Mac 桌面使用已安装依赖的 Python 执行 `python lan.py startup`，注册当前用户登录启动。只临时运行可用 `python lan.py serve`。设备 API 只监听回环 8793，令牌和队列在用户目录 .gemini-bridge-lan。项目别名在该目录的 projects.json 登记，或在 project-roots.json 配置专用父目录。与单机模式的配置独立。Mac 需先授权辅助功能并在 Gemini 中连接准确目录，使用 GeminiDock 时先为对应目录准备专用会话。Windows 需解锁并在任务界面显示文件夹控件。
2. 在网关运行 `python lan.py discover` 列出 SSH 配置中的候选主机。请先独立核对主机指纹，准备无交互 SSH 登录。配对示例为 `python lan.py pair --name mac --host office-mac --python /Users/me/bridge/.venv/bin/python --script /Users/me/bridge/lan.py`。Windows 使用远端可执行文件和脚本的完整路径，可用正斜杠。配对先查设备状态与授权目录，成功后记录到 ~/.gemini-bridge/peers.json。不会扫描网段或传输设备令牌。
3. 网关不用设置 BRIDGE_DEVICES（该变量指定旧式手动隧道）。用 `python install.py install-gateway --client codex` 注册，重载客户端。调用 gemini_devices 查在线状态，gemini_workspaces 查已连接目录，gemini_refresh_workspaces 强制刷新。普通查询缓存 45 秒，Windows 刷新会短暂展开文件夹菜单，设备忙时可能无法查询。只有设备注册的项目才能被调度。
4. 共享盘在网关 ~/.gemini-bridge/shares.json 中配置，如 `[{"source":"/srv/projects","device":"mac","target":"/Volumes/projects"}]`。在每个共享项目根目录运行 `python /path/to/lan.py mark` 一次，生成 .gemini-bridge-id，加入 Git 忽略列表，不要将其复制到独立副本。标识仅防误选，不验证源码同步，也不是身份凭据。
5. 用 gemini_resolve_workspace 传网关本机绝对 cwd 检查映射。每次任务都会重新检查完整路径、设备登记、Gemini 连接状态和标识，多个匹配时显式指定 device。设备入队及执行时复核标识。不同设备使用不同 request_id。不要将未经授权的项目数据送入模型。
6. 停用前先核对队列已空，执行与注册时相同解释器的 `python lan.py stop`。删除网关 peers.json 中对应设备配置后重载，设备状态和历史记录保留。

### 项目调用前检查

SSH 网关的 `gemini_devices()` 仅查询进程和队列。传入 `cwd` 可逐台复查当前项目，例如 `gemini_devices(cwd="/srv/projects/shop")`。仅空闲且队列为空的设备会检查目录，Windows 上可能短暂展开菜单。`project_ready` 只表示项目映射检查通过，`project_workspace` 为匹配的别名，失败时查看 `project_error`。旧版设备服务可能只返回通用错误。

Windows 已有任务窗口若只显示固定目录，只接受完整路径可验证的单个已登记目录。若无法识别，请在空闲时打开任务模式并显示文件夹选择器。映射盘可见不保证 Gemini 沙箱能执行 SMB 上的代码。Mac 需要在 Gemini 中连接项目本身，仅挂载共享盘不足以授权。请用实际任务和磁盘结果验证读写。
