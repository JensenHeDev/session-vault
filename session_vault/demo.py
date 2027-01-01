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
        if pct:
            s.limit, s.used = 200000, pct * 2000
        elif client == "claude":
            s.used = (i + 3) * 2453
        yield s.finish(end)
