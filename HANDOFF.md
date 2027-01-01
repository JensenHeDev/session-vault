# session-vault 1/1 DONE

## 当前进度

Windows 本地可试用版已交付。双击 `start-session-vault.cmd` 使用普通 Rust release 和系统 WebView2。当前 `target/release/session-vault.exe` 不含 desktop-probe，界面资源已嵌入。Python 保留兼容入口。无进行中的构建或测试实例。上窗的隔离测试残留目录已确认为空并移除。

已确认本轮仅处理关窗、验收和使用说明，保留既有混合工作区，不暂存、不提交、不打标签、不发布、不推送。无须用户确认的事项。只读来源对照仅核对摘要和汇总，不保存真实内容。

原版在普通空窗口上未稳定重现上窗超过 15 秒的等待，未能确定那一次的唯一原因。独立复现了可确定的一条延时路径，回环请求正文未完成时，关窗后监听已停止，但进程等了约 8.05 秒。现已限制桌面 HTTP 收尾等待时间，并让窗口退出不再只依赖 Tao 等到空闲重绘。测试的超时兜底不计作通过。

## 已改文件

- 本窗 `src/desktop.rs` 处理主窗口 CloseRequested / Destroyed，在 UI 线程通知 Win32 消息循环退出并正常返回；隐藏宿主后释放 WebView2，继续正常清理。
- 本窗 `src/main.rs` 桌面端给在途响应 1 秒收尾，然后释放 Tokio 运行时和未完成的套接字，已启动的阻塞文件操作仍会完成。浏览器入口继续原有的优雅关闭。
- 本窗 `tests/native_launcher.py` 通过脚本启动真实可见窗口，以 Windows UI Automation 检查“已同步”、合成会话标题和详情按钮或空状态。验证普通关窗、未完成请求下的系统关窗、退出码、进程树、重新绑定端口、临时配置、只读来源和探针开关。隐藏探针模式隔离演示导出。
- 本窗 `README.md`、`HANDOFF.md` 更新默认启动、构建依赖、Python 兼容、并发与内存预算、验证步骤和本地交付状态。
- 上窗已有 `Cargo.toml`、`Cargo.lock`、`src/`、`start-session-vault.cmd`、`tests/desktop_probe.js`、`tests/native_bench.py`、`tests/native_parity.py` 等 Rust 实现与验证文件，以及更早的 Python、Web 和测试修改，全部保留。构建产物在被忽略的 target 目录。

## 验证结果

- `cargo fmt --all -- --check`、`cargo clippy --quiet --locked --release --all-targets --all-features -j 3 -- -D warnings` 通过。`cargo test --quiet --release --locked -j 3` 通过 19 项合成测试，真实对照默认忽略 1 项。
- `cargo test --release --locked -q -j 3 local_parity -- --ignored --nocapture` 已单独通过，517 条同版本记录，0 条版本变化，字段差异 0。普通版 `--check` 汇总 Codex 206、Claude 2、AG 309，跳过 0，AG 其中 1 条不完整。活动源可能变化，两次读取间版本不同的记录会单列，邻接链也可能受影响。
- `python -B -m unittest discover -q` 通过 78 项。桌面虚拟环境下 `tests.desktop_smoke` 和 `tests.desktop_startup` 均通过。Node 对 app.js 和 desktop_probe.js 的语法检查通过。
- 构建 desktop-probe 后执行 `python -B -m tests.native_launcher --probe-demo` 通过，验证隐藏窗口接力链、暂停恢复、分享隔离、演示导出、忽略恢复和配置清理。随后 `cargo build --release --locked -j 3` 已恢复普通版，二进制未检出探针脚本或参数标记，`--check --demo` 返回 0，附加 `--probe` 返回 2。
- `python -B -m tests.native_launcher` 通过。另实测可执行文件缺失时默认脚本调用 Cargo 恢复相同普通版（本机已有构建缓存），文件存在时直接启动。最终可见合成列表与详情 WM_CLOSE 至退出码 0 为 0.500 秒，空列表带未完成请求 SC_CLOSE 至退出码 0 为 1.172 秒。均无 Python 子进程，应用与 WebView2 子进程退出，原端口可绑定监听，临时配置删除，源未改写，未使用测试兜底。启动早期额外 3 次关窗均在 1 秒内退出并清理配置。
- 本窗未改扫描和首屏路径，README 沿用上窗三组交替测试的中位数。列表详情 1.297 → 0.516 秒，同步 2.844 → 1.891 秒。含 WebView2 的进程树工作集峰值 / 稳定值 724.2 / 507.5 → 485.0 / 451.2 MiB，私有提交量峰值 / 稳定值 560.4 / 309.3 → 360.7 / 323.3 MiB，稳定私有提交量增加 14.0 MiB。工作集相加会重复计算共享页。

## 下一步清单

- 本轮无剩余开发或待核实的验收。直接双击启动脚本试用，也可从仓库根目录运行 `.\target\release\session-vault.exe --desktop --demo` 查看合成数据。
- 后续如要重编探针，按 README 在测试后恢复普通版并运行 `python -B -m tests.native_launcher`。如有新关窗超时，区分窗口消息循环、监听状态、扫描和 WebView2 配置占用，仅记录阶段和耗时。
- 正式发布及远端操作不在本轮范围内。
