"""Offline, synthetic walkthrough. No filesystem sources are opened in demo mode."""
import time

from .model import Session


def examples():
    now = int(time.time())
    rows = [
        ("codex", "数据索引", "接口开发", "running", 8, 27, 57, 1),
        ("claude", "界面设计", "性能优化", "running", 5, 14, 0, 3),
        ("ag", "视频制作", "自动化", "idle", 12, 38, 0, 8),
        ("codex", "会话管理", "工具集成", "done", 7, 25, 86, 12),
        ("claude", "测试验证", "故障排查", "running", 4, 17, 0, 23),
        ("ag", "环境配置", "部署发布", "aborted", 3, 8, 0, 42),
        ("codex", "代码重构", "数据存储", "done", 6, 18, 36, 54),
        ("ag", "文档整理", "版本管理", "idle", 9, 19, 0, 75),
        ("claude", "模型接入", "接口开发", "error", 11, 32, 0, 126),
        ("codex", "项目交接", "代码审查", "done", 3, 12, 28, 204),
        ("ag", "图像处理", "动画效果", "idle", 5, 14, 0, 235),
        ("claude", "方案规划", "自动化", "done", 8, 37, 0, 566),
    ]
    for i in range(48):
        client, topic, topic2, state, turns, calls, pct, age = rows[i % len(rows)]
        if i >= len(rows):
            age += (i - 11) ** 2 * 14
            state = "idle" if client == "ag" else "done"
        s = Session.create(client, f"example-{i}")
        s.topics = [topic, topic2]
        s.add_text(topic + " " + topic2 + (" database" if topic == "数据索引" else ""))
        end = now - age * 60
        projects = ["Atlas Search", "Paper Studio", "Northwind", "Atlas Search", "Paper Studio",
                    "Lumen", "Atlas Search", "Northwind", "Lumen", "Atlas Search", "Canvas", "Lumen"]
        titles = ["为搜索索引加入增量更新", "校准侧栏间距和夜间对比度", "批量渲染与视频导出",
                  "接入跨窗口的会话索引", "排查首屏渲染延迟", "修复发布环境依赖",
                  "拆分全文检索模块", "整理版本变更说明", "修复模型连接超时",
                  "规划多端检索与交接", "批量导出缩略图", "梳理接口升级计划"]
        s.cwd = "C:\\Demo\\" + projects[i % 12]
        s.title = titles[i % 12]
        if i in (0, 3, 6, 9):
            s.relay = "synthetic-search"
        if i == 1:
            state = "waiting"
        if i == 3:
            s.compactions = 1
        kinds = []
        for j in range(turns):
            kinds.append("user")
            kinds.extend(["call", "result"] * (calls // turns + int(j < calls % turns)))
            kinds.append("reply")
        if state in ("done", "aborted", "error"):
            kinds.append(state)
        for j, kind in enumerate(kinds):
            s.event(end - (len(kinds) - 1 - j) * 19, kind)
        s.state = state
        s.add_text(s.title + "，保留现有测试，完成后说明验证结果。", True, end - 160)
        if i == 0:
            s.add_text("先复用现有文件快照，只在内容变化时重建对应索引。", at=end - 130)
            s.files = {"src/index.py": end - 85, "tests/test_index.py": end - 75}
            for path in s.files:
                s.note(s.files[path], "tool", "apply_patch")
                s.note(s.files[path], "file", path)
            s.note(end - 60, "tool", "exec_command")
            s.note(end - 60, "command", "python -m unittest tests.test_index")
            s.note(end - 39, "outcome", "退出码 0")
            s.add_text("增量更新已接入，索引测试全部通过。正在核对文件被替换时的回退行为。", at=end)
        elif state == "error":
            s.note(end, "error", "TimeoutError: local test endpoint timed out")
        elif state == "waiting":
            s.note(end, "question", "侧栏默认显示全部项目，还是只显示最近打开的项目？")
        else:
            s.add_text(s.title + "的实现与回归结果已整理。", at=end)
        if pct:
            s.limit, s.used = 200000, pct * 2000
        elif client == "claude":
            s.used = (i + 3) * 2453
        yield s.finish(end)
