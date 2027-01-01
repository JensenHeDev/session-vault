use crate::{model::*, projects::Records};
use std::sync::Arc;

pub fn examples() -> Records {
    let rows = [
        (
            "codex",
            "数据索引",
            "接口开发",
            "running",
            8,
            27,
            57,
            1,
            "Atlas Search",
            "为搜索索引加入增量更新",
        ),
        (
            "claude",
            "界面设计",
            "性能优化",
            "running",
            5,
            14,
            0,
            3,
            "Paper Studio",
            "校准侧栏间距和夜间对比度",
        ),
        (
            "ag",
            "视频制作",
            "自动化",
            "idle",
            12,
            38,
            0,
            8,
            "Northwind",
            "批量渲染与视频导出",
        ),
        (
            "codex",
            "会话管理",
            "工具集成",
            "done",
            7,
            25,
            86,
            12,
            "Atlas Search",
            "接入跨窗口的会话索引",
        ),
        (
            "claude",
            "测试验证",
            "故障排查",
            "running",
            4,
            17,
            0,
            23,
            "Paper Studio",
            "排查首屏渲染延迟",
        ),
        (
            "ag",
            "环境配置",
            "部署发布",
            "aborted",
            3,
            8,
            0,
            42,
            "Lumen",
            "修复发布环境依赖",
        ),
        (
            "codex",
            "代码重构",
            "数据存储",
            "done",
            6,
            18,
            36,
            54,
            "Atlas Search",
            "拆分全文检索模块",
        ),
        (
            "ag",
            "文档整理",
            "版本管理",
            "idle",
            9,
            19,
            0,
            75,
            "Northwind",
            "整理版本变更说明",
        ),
        (
            "claude",
            "模型接入",
            "接口开发",
            "error",
            11,
            32,
            0,
            126,
            "Lumen",
            "修复模型连接超时",
        ),
        (
            "codex",
            "项目交接",
            "代码审查",
            "done",
            3,
            12,
            28,
            204,
            "Atlas Search",
            "规划多端检索与交接",
        ),
        (
            "ag",
            "图像处理",
            "动画效果",
            "idle",
            5,
            14,
            0,
            235,
            "Canvas",
            "批量导出缩略图",
        ),
        (
            "claude",
            "方案规划",
            "自动化",
            "done",
            8,
            37,
            0,
            566,
            "Lumen",
            "梳理接口升级计划",
        ),
    ];
    let now = now();
    (0..48)
        .map(|i: usize| {
            let (client, a, b, mut state, turns, calls, pct, mut age, project, title) =
                rows[i % 12];
            if i >= 12 {
                age += ((i - 11) as i64).pow(2) * 14;
                state = if client == "ag" { "idle" } else { "done" }
            }
            let end = now - age * 60;
            let mut s = Session::new(client);
            s.key = digest(&format!("example-{i}"));
            s.topics = vec![a, b];
            s.text(
                None,
                &format!("{a} {b}{}", if a == "数据索引" { " database" } else { "" }),
                false,
            );
            s.cwd = format!("C:\\Demo\\{project}");
            s.title = title.into();
            if matches!(i, 0 | 3 | 6 | 9) {
                s.relay = "synthetic-search".into()
            }
            if i == 1 {
                state = "waiting"
            }
            if i == 3 {
                s.compactions = 1
            }
            let mut kinds = vec![];
            for j in 0..turns {
                kinds.push("user");
                for _ in 0..calls / turns + i32::from(j < calls % turns) {
                    kinds.extend(["call", "result"])
                }
                kinds.push("reply")
            }
            if matches!(state, "done" | "aborted" | "error") {
                kinds.push(state)
            }
            for (j, k) in kinds.iter().enumerate() {
                s.event(end - (kinds.len() - 1 - j) as i64 * 19, k)
            }
            s.state = state;
            s.text(
                Some(end - 160),
                &format!("{title}，保留现有测试，完成后说明验证结果。"),
                true,
            );
            if i == 0 {
                s.text(
                    Some(end - 130),
                    "先复用现有文件快照，只在内容变化时重建对应索引。",
                    false,
                );
                for (path, t) in [
                    ("src/index.py", end - 85),
                    ("tests/test_index.py", end - 75),
                ] {
                    s.files.insert(path.into(), t);
                    s.note(t, "tool", "apply_patch");
                    s.note(t, "file", path)
                }
                s.note(end - 60, "tool", "exec_command");
                s.note(end - 60, "command", "python -m unittest tests.test_index");
                s.note(end - 39, "outcome", "退出码 0");
                s.text(
                    Some(end),
                    "增量更新已接入，索引测试全部通过。正在核对文件被替换时的回退行为。",
                    false,
                )
            } else if state == "error" {
                s.note(end, "error", "TimeoutError: local test endpoint timed out")
            } else if state == "waiting" {
                s.note(
                    end,
                    "question",
                    "侧栏默认显示全部项目，还是只显示最近打开的项目？",
                )
            } else {
                s.text(
                    Some(end),
                    &format!("{title}的实现与回归结果已整理。"),
                    false,
                )
            }
            if pct != 0 {
                s.limit = 200000;
                s.used = pct * 2000
            } else if client == "claude" {
                s.used = (i as u64 + 3) * 2453
            }
            s.finish(end);
            (s.key.clone(), Arc::new(s))
        })
        .collect()
}
