<p align="center">
  <strong>简体中文</strong> &nbsp;|&nbsp; <a href="README.en.md">English</a>
</p>

<p align="center">
  <img src="assets/session-vault-demo.png" width="100%" alt="Session Vault · 本地多客户端只读 AI 会话工作台（合成演示数据）">
</p>

<p align="center">
  <a href="https://github.com/JensenHeDev/session-vault/releases/latest"><img alt="最新版本" src="https://img.shields.io/github/v/release/JensenHeDev/session-vault?color=10b981"></a>
  <a href="https://github.com/JensenHeDev/session-vault"><img alt="Windows Rust + WebView2" src="https://img.shields.io/badge/Windows-Rust%20%2B%20WebView2-0d9488"></a>
  <a href="https://github.com/JensenHeDev/session-vault"><img alt="Strict Read-Only" src="https://img.shields.io/badge/Source-Strict%20Read--Only-0f766e"></a>
  <a href="https://github.com/JensenHeDev/session-vault/blob/main/LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-516173"></a>
</p>

<p align="center">
  <a href="#启动"><strong>快速上手</strong></a> &nbsp;·&nbsp;
  <a href="https://github.com/JensenHeDev/session-vault/releases/tag/v0.2.0"><strong>下载 v0.2.0</strong></a> &nbsp;·&nbsp;
  <a href="#工作台">工作台能力</a> &nbsp;·&nbsp;
  <a href="#来源与读取边界">来源与边界</a> &nbsp;·&nbsp;
  <a href="#本机数据与隐私">隐私与安全</a> &nbsp;·&nbsp;
  <a href="CHANGELOG.md">版本变更</a> &nbsp;·&nbsp;
  <a href="LICENSE">MIT</a>
</p>

# Session Vault v0.2

在一个本机工作台查看 **Codex / Orca**、**Claude Code** 和 **Antigravity** 会话，按项目复盘、检查异常、接续下一窗。对客户端存储严格只读，MIT 许可。

> 上方界面截图使用 `--demo` 合成演示数据生成，不含任何真实会话或本机路径。

## 启动

**Windows 单文件版**可直接双击 `SessionVault.exe` 进入桌面端，不弹出控制台。只需系统安装 Microsoft Edge WebView2 Runtime，无需 Python、Rust 或仓库目录。窗口关闭后会停止扫描和回环服务、释放内存索引，并清理本次 WebView2 临时配置。

普通构建会同时生成两个入口，共用同一套索引和界面代码。

- `target\release\session-vault-desktop.exe` 是独立桌面版。单独复制这个文件即可分发，可重命名为 `SessionVault.exe`。要只看合成会话，运行 `.\SessionVault.exe --demo`。
- `target\release\session-vault.exe` 保留命令行参数和无参数的本机服务模式。仓库内双击 [start-session-vault.cmd](start-session-vault.cmd) 会用 `--desktop` 启动它。

网页资源和图标均已嵌入两个程序。`session_vault/mark.ico` 由 [原始标识](session_vault/web/mark.svg) 生成，包含 16 到 256 像素的 12 种尺寸。标题栏与任务栏分别加载内嵌的小图标和大图标。

如果缺少可执行文件，脚本会先运行 `cargo build --release --locked -j 3`。从源码编译需要当前稳定版 Rust（Windows MSVC 工具链，含 Cargo）、Visual Studio Build Tools 的“使用 C++ 的桌面开发”工作负载和 Windows SDK。首次构建需能获取 Cargo.lock 锁定的依赖，SQLite 随程序编译。更新 Rust 代码或 Web 资源后，请先关窗，再在仓库根目录手动重建，脚本不会检查源码时间。

| 目的 | 在仓库根目录运行（PowerShell） |
| --- | --- |
| 编译普通版 | `cargo build --release --locked -j 3` |
| 打开独立窗口 | `.\target\release\session-vault.exe --desktop` |
| 仅用合成会话试用 | `.\target\release\session-vault.exe --desktop --demo` |
| 打开默认浏览器 | `.\target\release\session-vault.exe --open` |
| 只读检查本机来源，输出计数后退出 | `.\target\release\session-vault.exe --check` |

桌面端自动分配 IPv4 回环端口。浏览器模式默认使用 8765，冲突时添加 `--port 8766`，按 Ctrl+C 结束。桌面端及 `--open` 每次启动生成临时访问凭证。直接运行不带参数的命令行版 `session-vault.exe` 或 `python -B -m session_vault` 可手动访问 <http://127.0.0.1:8765/>，这种模式没有临时凭证，仅限可信的个人设备。

### Python 兼容入口

保留 Python 3.11+ 实现。浏览器模式只需标准库，运行 `python -B -m session_vault --open`，加 `--demo` 可只看合成会话。只读计数使用 `python -B -m session_vault --check`。如需 Python 桌面窗口，请安装 WebView2 Runtime 和 [桌面依赖](requirements-desktop.txt)。

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-desktop.txt
.venv\Scripts\python.exe -B -m session_vault --desktop
```

## 工作台

每次打开都会在内存中建立索引。先按文件最近修改时间安排读取，通过只读校验的会话会分批显示，可立即搜索和查看详情。顶部显示已处理文件数，扫描期间的搜索结果、统计和接力链会随新记录补全。已选中的会话保持选中。文件数与去重后的会话数可能不同。

Rust 首次扫描有至少 8 个待解析文件时，在应用进程内按可用并行度使用至多 3 个解析线程，无法创建工作线程时串行读取。WebView2 另有自己的子进程。Python 兼容版在至少 48 个待解析文件时使用至多 6 个临时解析进程。两种实现复扫都按文件版本复用未变化的记录，整批完成后更新列表。

Rust 解析队列按主库大小加两倍 WAL 大小估算每个数据库的开销，同时在解析的任务共用 **48 MiB 预算**。单库估算超出预算时独占队列，仍受下文的单库读取上限约束。JSONL 逐行读取，过滤后的搜索文本以 LZ4 压缩驻留内存。队列预算只控制解析并发，常驻索引、事件、解压缓冲区、SQLite 和 WebView2 仍会占用内存，进程总量可能超过 48 MiB。

- **会话总览**默认按完整项目路径归组。单击项目行折叠，侧栏选项目或客户端，按 `/` 搜索。关键词以空格分隔，全部命中才返回，支持标题、目录、改动文件、请求、回复和短编号。时间线按末次活动日期排列。窗口使用系统本地时间。
- **接力链**默认露出起点标题和最新一棒的摘要。单击列表里的棒数展开，再点其中一棒查看战报。右侧“接力脉络”按开始时间列出全链、每棒轮次、上下文和最近回复。只连接同客户端、同完整项目路径的记录，优先采用接力标识、上游会话和交接引用。缺少标识时结合相邻窗口的交接提示及时间间隔推断（最多 48 小时，容许 30 秒时间偏差），界面标注“交接提示推断”。无路径的会话不推断接力。推断可能漏合或误合，时间线可逐条核对。
- **本机复盘**展示真实标题，缺少独立标题时截取首条请求，再缺失时显示固定主题。目录按钮仅尝试打开记录中已存在的本地目录，拒绝文件、网络路径、链接与联接。对话最近在前，展开执行记录可看命令和改动，错误单列。文件列表基于可识别的工具结果，无法覆盖任意脚本产生的修改。交接摘要从最近请求、回复、文件、命令与错误整理，未自动验证执行结果。
- **对外分享**切换到独占预览，服务器只用固定主题、状态、计数、时间和规则生成摘要。项目、标题、标识、正文、文件、命令和错误原文不进入分享详情。切换时清空页面中的本机列表、搜索内容与弹窗，重载页面后保持遮蔽。按 Esc 或点击返回本机会重新显示私密信息。时间和主题仍可能有辨识性。复制与导出均使用当前版本，若预览内容已变或快照滞后，需刷新确认后再保存。
- **需关注**包含明确错误、待用户处理、疑似卡死和仍在运行的高水位会话。已完成、空闲、主动刹车与历史风险保留体检信息。可对异常或疑似卡死点击“已核对，忽略”，从“已忽略”恢复。忽略仅针对该次记录，后续活动改变异常指纹会再次提醒。演示模式忽略操作仅在内存生效。
- **只读数据源**提供来源统计和近 24 小时活动。每 10 秒复扫，暂停刷新只冻结界面。同一会话更新时可继续阅读，新增消息不会重置已展开的记录和阅读位置。切换会话、进入分享预览或来源校验失效时会清除旧战报。没有恢复会话、发消息或执行日志命令的能力。

## 来源与读取边界

| 客户端 | 默认位置（相对用户主目录） | 解析范围 |
| --- | --- | --- |
| Codex / Orca | `.codex/sessions`、`.codex/archived_sessions`、可选 `.codex/session_index.jsonl` | Codex JSONL 与可用标题。按客户端根目录、文件名、会话标识与工作区合并当前和归档副本，优先选取可读副本。不读取 Orca 编排库和配置。 |
| Claude Code | `.claude/projects` | 主会话 JSONL、标题和工具事件，跳过更深的子代理目录。输入用量含缓存。 |
| Antigravity | `.gemini/antigravity/conversations` | 内存快照中的步骤表和可用工作区元数据。按步骤类型 14、15、132 推断用户请求、助手回复和工具步骤。未知二进制结构不展开。 |

可用 `CODEX_HOME`、`CLAUDE_CONFIG_DIR` 和 `SESSION_VAULT_AG_HOME` 指定根目录，最后一个应指向包含 `conversations` 的目录。只使用可信的本机目录。程序不会创建缺失的客户端目录。

- 显式请求授权、提问工具及明确等待确认的回复优先判为待用户处理。未完成的运行态静默至少 15 分钟才推断疑似卡死。长任务仍可能误判。非零命令退出码记入执行错误，不单独判为客户端崩溃。人工中止、明确取消和已完成的主动交接刹车单独显示。
- 上下文使用最近用量估算。达到已知窗口 80%、未知容量时达到 150,000 tokens，或运行中累计 65 次工具调用时提示。工具调用数不等于平台轮次。压缩仅统计可识别的压缩事件，0 次表示未见记录。
- 每会话最多索引 2 MiB 搜索文本，超限保留开头 512 KiB 和最近内容。保留最近 500 个事件用于轮次概况，本机时间线最多 240 项、约 64,000 字符，单项超过 2,400 字符时节选，最多列出 100 个改动文件。统计覆盖可解析的完整事件流。
- 使用只读文件句柄，拒绝链接、联接和非常规文件，校验打开前后的身份与版本。超过 8 MiB 的 JSONL 行跳过并标注不完整。SQLite 只打开内存副本，静态主库上限 256 MiB。有非空 WAL 时验证并叠加已提交帧，主库加 WAL 上限 128 MiB。应用不打开 SHM，不执行检查点。读取冲突后清除旧正文，标记滞后并重试。

## 本机数据与隐私

本轮修订在会话标识中区分来源，在异常指纹中加入文件版本。旧版忽略标记留在原处，不会自动套用到新指纹，之前忽略的异常可能重新出现。多个窗口会在下一次扫描时同步标记。仅接受本地目录，拒绝来源链接、多重硬链接以及与客户端存储重叠的写入位置。Windows 桌面端需要安全可用的系统临时目录，WebView2 使用独立的临时配置目录。

应用自身目录在 Windows 为 `%LOCALAPPDATA%\SessionVault`，其他系统默认 `~/.local/state/session-vault`。仅在明确忽略时写入 `reviewed` 下按异常指纹命名的空文件，恢复时删除对应标记。手动导出写入 `exports`，保存后可直接打开目录。文件名采用时间和随机后缀，不覆盖旧文件。索引只驻留内存。

本机详情和本机导出含私密正文。应用过滤常见凭据行与私钥块，不保证识别所有自定义格式。不要对外分享本机版、真实截图或客户端文件。运行时不加载外部脚本、字体或模型。服务仅绑定 IPv4 回环地址，不记录正文、查询或请求日志。请勿转发端口，系统剪贴板、WebView 运行时与系统换页由操作系统管理。

## 测试与复核

以下命令从仓库根目录运行。默认单元测试使用合成数据。Windows 桌面测试需要可交互的桌面和 WebView2，运行前请关闭正在使用的 Session Vault 窗口。

| 检查 | 命令 |
| --- | --- |
| Rust 格式与静态检查 | `cargo fmt --all -- --check` 和 `cargo clippy --locked --release --all-targets --all-features -j 3 -- -D warnings` |
| Rust 合成回归，跳过本机来源对照 | `cargo test --locked --release -j 3` |
| Python 合成回归 | `python -B -m unittest discover` |
| Python 桌面交互与首屏，使用上面的虚拟环境 | `.venv\Scripts\python.exe -B -m tests.desktop_smoke`、`.venv\Scripts\python.exe -B -m tests.desktop_startup` 和 `.venv\Scripts\python.exe -B -m tests.desktop_refresh` |

**普通版关窗验收**使用 Windows PowerShell 的 UI Automation 和测试专用的 psutil。后者只装在被忽略的构建目录，应用运行时无需安装。

```powershell
python -m pip install --target target/bench-deps psutil
cargo build --release --locked -j 3
python -B -m tests.native_launcher
python -B -m tests.native_launcher --standalone target/release/session-vault-desktop.exe
```

`--standalone` 可传入实际分发的 EXE 路径。测试从临时目录无参数启动，向隔离的合成来源追加一条回复，等待自动刷新后在右侧读到新回复。两种入口均检查文件图标资源、标题栏与任务栏图标句柄。`tests.desktop_refresh` 在 WebView2 中延迟详情响应，核对滚动锚点、键盘焦点、同秒记录的展开状态、Markdown、快照失效与恢复、分享隔离。

无参数测试通过默认脚本打开两个独立的可见窗口，分别使用隔离的合成会话和空来源。第一轮等到“已同步”、会话标题和详情中的“复制交接”按钮可见，再发送 `WM_CLOSE`。第二轮显示空列表后，保留一个未传完的本机请求并发送系统关窗命令。两轮均要求应用在 5 秒内正常退出，另行核对 WebView2 子进程退出、临时配置清理、原端口可重新绑定以及来源未被改写。最后检查普通版拒绝 `--probe`。超时后的清理不计通过。

**可选桌面探针**在隐藏窗口用合成数据验证接力链、暂停恢复、分享隔离、导出和忽略恢复。测试将导出写到临时目录。探针构建会替换同一路径的程序，结束后必须重新构建普通版，直接双击脚本会复用现有文件。

```powershell
try {
    cargo build --release --locked --features desktop-probe --bin session-vault -j 3
    if ($LASTEXITCODE -ne 0) { throw "Probe build failed" }
    python -B -m tests.native_launcher --probe-demo
    if ($LASTEXITCODE -ne 0) { throw "Probe failed" }
} finally {
    cargo build --release --locked -j 3
    if ($LASTEXITCODE -ne 0) { throw "Standard build failed" }
}
```

### 可选的本机只读对照

以下两项会读取本机真实来源。请只在有权读取这些记录的设备上运行。

- `cargo test --release --locked -j 3 local_parity -- --ignored --nocapture` 调用 PATH 中的 Python，按字段摘要核对同版本记录，只输出耗时、计数和差异字段名。两次扫描间更新的记录计入 `different_version`，不算匹配。活动记录也可能影响相邻接力链，建议在来源稳定时复核差异。
- `python -B -m tests.native_bench 3` 依赖 Python 桌面虚拟环境、psutil 和启用 `desktop-probe` 的 Rust 程序。如需复测，可在上面 `try` 块的合成测试成功后运行，保留 `finally` 还原步骤。该命令交替启动两端的隐藏窗口，只输出时间、进程数和内存统计。

本机一次三组交替对照的中位数如下。每次从新进程开始，不复用应用索引，未清空系统文件缓存。页面约每 32 毫秒检查一次，进程约每 31 毫秒采样一次。稳定值取同步后 1 至 1.8 秒内的采样中位数。结果随来源规模、硬件和 WebView2 版本变化。

| 指标 | Python | Rust |
| --- | ---: | ---: |
| 列表与详情就绪 | 1.297 秒 | 0.516 秒 |
| 显示已同步 | 2.844 秒 | 1.891 秒 |
| 应用工作集，峰值 / 稳定 | 388.1 / 151.4 MiB | 141.3 / 69.5 MiB |
| 含 WebView2 的进程树工作集，峰值 / 稳定 | 724.2 / 507.5 MiB | 485.0 / 451.2 MiB |
| 含 WebView2 的进程树私有提交量，峰值 / 稳定 | 560.4 / 309.3 MiB | 360.7 / 323.3 MiB |

应用工作集包含解析进程，不含 WebView2。跨进程工作集求和会重复计算共享页。这组数据中，Rust 的整树稳定私有提交量增加了 **14.0 MiB**，峰值和稳定工作集均下降。

[MIT License](LICENSE)
