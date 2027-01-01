"""The public projection deliberately has no free-form text fields."""
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime

from hashlib import blake2s
import re

from .search import SearchBuffer, searchable

CLIENTS = {"codex": "Codex / Orca", "claude": "Claude Code", "ag": "Antigravity"}
STATES = {"running": "活跃中", "stalled": "疑似停滞", "done": "已完成",
          "error": "异常", "aborted": "已中断", "idle": "空闲", "unknown": "未知"}
EVENTS = {"start": "开始处理", "user": "收到用户请求", "reply": "助手回复",
          "call": "发起工具调用", "result": "收到工具结果", "error": "记录到错误",
          "aborted": "任务中断", "done": "本轮完成", "compact": "上下文压缩",
          "step": "记录到步骤", "failed": "工具执行失败"}
SIGNALS = {
    "error": "末次处理出现错误，请在原客户端核实",
    "aborted": "末次处理已中断，继续前请确认执行进度",
    "stalled": "处理开始后至少 15 分钟无新记录，可能仍在等待",
    "pending": "仍有工具调用未见对应结果",
    "context": "上下文用量达到窗口的 80%，建议准备交接",
    "large": "最近一次输入达到 150k tokens，建议核对上下文余量",
    "long": "本会话已累计 65 次工具调用，建议整理阶段成果",
    "limited": "可搜索文本超过 2 MiB，仅保留开头和最近内容，事件统计仍覆盖全程",
    "partial": "存在不完整或无法解析的记录，统计可能偏低",
    "stale": "数据源正在变动或不可读，当前快照可能滞后",
    "clock": "事件时间超前，请检查本机时钟",
}
# Only these fixed labels may be derived from user input. Never output matching text.
TOPICS = {
    "会话管理": r"会话|session", "数据索引": r"索引|检索|搜索|search",
    "界面设计": r"界面|布局|样式|前端|设计稿|\bui\b|css|frontend",
    "视频制作": r"视频|video|剪辑", "图像处理": r"图片|图像|绘图|image",
    "动画效果": r"动画|animation", "音频处理": r"音频|音乐|audio",
    "自动化": r"自动化|automation|定时|脚本", "工具集成": r"插件|集成|扩展|plugin|\bmcp\b|skill",
    "接口开发": r"接口|\bapi\b|http", "数据存储": r"数据库|sqlite|存储|database",
    "环境配置": r"环境|配置|安装|依赖|config|install", "模型接入": r"模型|model|推理",
    "性能优化": r"性能|提速|延迟|速度|performance", "故障排查": r"报错|错误|失败|排查|bug|error|修复|fix",
    "测试验证": r"测试|验收|test|回归", "代码审查": r"审查|review|检查代码",
    "代码重构": r"重构|refactor", "文档整理": r"文档|说明书|readme|文案",
    "版本管理": r"分支|合并|提交|git|commit", "部署发布": r"部署|发布|打包|deploy|release",
    "代码开发": r"开发|编码|编程|实现|代码|编写", "文件处理": r"文件|目录|路径|导出|导入|格式|file",
    "数据分析": r"分析|统计|报表|图表|数据|分析图", "网络连接": r"网络|代理|连接|端口|network|proxy",
    "应用开发": r"应用|软件|客户端|程序|app\b", "网页开发": r"页面|网站|网页|浏览器|web|html",
    "任务执行": r"任务|执行|运行|启动|命令", "功能迭代": r"功能|优化|改进|更新|升级|调整|修改",
    "项目交接": r"交接|接力|handoff", "方案规划": r"规划|方案|计划|plan",
}


def number(value):
    return value if type(value) is int and 0 <= value < 10**12 else 0


def stamp(value):
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        if isinstance(value, (float, int)) and 0 < value < 32_503_680_000:
            return int(value)
    except (ValueError, OverflowError, OSError):
        pass
    return 0


@dataclass
class Session:
    client: str
    key: str
    started: int = 0
    last: int = 0
    state: str = "unknown"
    turns: int = 0
    calls: int = 0
    pending: int = 0
    errors: int = 0
    used: int = 0
    limit: int = 0
    partial: bool = False
    stale: bool = False
    topics: list = field(default_factory=list)
    events: deque = field(default_factory=lambda: deque(maxlen=500))
    index: bytes = field(default=b"", repr=False)
    limited: bool = False
    _text: SearchBuffer = field(default_factory=SearchBuffer, repr=False)

    @classmethod
    def create(cls, client, identity):
        key = blake2s(str(identity).encode("utf-8", "replace"), digest_size=10).hexdigest()
        return cls(client, key)

    def observe(self, at):
        if at:
            self.started = min(self.started or at, at)
            self.last = max(self.last, at)

    def event(self, at, kind):
        self.observe(at)
        self.events.append((at or self.last, kind))
        self.turns += kind == "user"
        self.calls += kind == "call"
        self.errors += kind in ("error", "failed")
        if kind in ("start", "user", "call", "result", "reply"):
            self.state = "running"
        elif kind == "failed":
            self.state = "error"
        elif kind in ("done", "error", "aborted"):
            self.state = kind

    def add_text(self, value, user=False):
        text = searchable(value)
        if not text:
            return
        if user and len(self.topics) < 3:
            matches = []
            for label, regex in TOPICS.items():
                match = re.search(regex, text[:1000])
                if match and label not in self.topics:
                    matches.append((match.start(), label))
            self.topics = (self.topics + [v for _, v in sorted(matches)])[:3]
        self._text.append(text)

    def finish(self, fallback):
        if not self.last:
            self.partial = True
            self.started = self.last = fallback
        self.index = self._text.freeze()
        self.limited = self._text.limited
        self._text = SearchBuffer()
        return self

    def matches(self, words):
        labels = " ".join([CLIENTS[self.client], self.key, *self.topics]).casefold().encode()
        return all(word in labels or word in self.index for word in words)

    def summary(self, now):
        state = self.state
        if state == "running" and now - self.last >= 900:
            state = "stalled"
        if self.stale or self.last > now + 300:
            state = "unknown"
        flags = [state] if state in ("error", "aborted", "stalled") else []
        if self.pending and state != "running":
            flags.append("pending")
        if self.limit and self.used >= self.limit * .8:
            flags.append("context")
        elif not self.limit and self.used >= 150_000:
            flags.append("large")
        if self.calls >= 65:
            flags.append("long")
        if self.last > now + 300:
            flags.append("clock")
        if self.partial:
            flags.append("partial")
        if self.limited:
            flags.append("limited")
        if self.stale:
            flags.append("stale")
        return dict(id=self.key, client=self.client, start=self.started, last=self.last,
                    state=state, turns=self.turns, calls=self.calls, errors=self.errors,
                    used=self.used, limit=self.limit, pending=self.pending,
                    topics=self.topics, flags=flags)
