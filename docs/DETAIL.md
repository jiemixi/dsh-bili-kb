# B站视频知识库

把一个 B 站 UP 主的视频批量变成可检索的文字资料，用于导入知识库（例如 DeepTutor）。

## 它做什么

1. **列清单**：读取 UP 主空间的全部视频（标题、时长、发布日期），写入本地任务库。
2. **下音频**：只下载音轨（约 1~5 MB/条），不下载视频。
3. **检语言**：先探测音频语言，再按该语言转写（避免强制语言导致的乱码）。
4. **本地转写**：faster-whisper 在本机 CPU 上运行，不联网、不上传音频。
5. **质量门禁**：语言置信度、时长覆盖率、异常字符、复读率、文本密度五项检查，不达标的条目单独标记，不会静默通过。
6. **出 Markdown**：每条视频一份文档，带时间戳，可直接拖进知识库。

## 提供的工具

| 工具 | 作用 |
|---|---|
| `bili_kb_list` | 拉取某个 UP 主的完整视频清单 |
| `bili_kb_run` | 后台启动转写（可限条数，可反复追加） |
| `bili_kb_status` | 查看进度与质量报告 |
| `bili_kb_doctor` | 检查 Python、yt-dlp、模型、cookie 是否就绪 |

## 前置条件

- **Python 3.10 以上**（建议直接运行 `assets/setup.ps1`，它会自动建虚拟环境）
- **B 站 cookie**：浏览器登录后取 `SESSDATA`，保存为纯文本放到数据目录的 `cookies-bili.txt`
- 首次需要下载转写模型（约 460 MB）

`assets/setup.ps1` 会完成：创建 venv、安装 `yt-dlp` 与 `faster-whisper`、从国内模型站下载 `faster-whisper-small`。

## 使用流程

1. 运行 `assets/setup.ps1` 初始化环境（只需一次）。
2. 把 `SESSDATA` 写进 `cookies-bili.txt`。
3. 对 DSH 说：`用 bili_kb_list 拉这个 UP 主的清单：<空间链接>，库名 <名字>`。
4. 再让它跑：`用 bili_kb_run 跑 10 条`。
5. 中途随时 `bili_kb_status` 看进度；中断后重跑会从断点继续。
6. 把生成目录里的 `.md` 拖进你的知识库。

## 数据位置

默认在 `%USERPROFILE%\.dsh\bili-kb\`：

```
bili-kb/
  venv/                  Python 环境
  models/                转写模型
  cookies-bili.txt       你的 cookie
  <库名>/
    jobs.jsonl           任务状态（断点续跑依据）
    audio/               音轨
    docs/                生成的 Markdown
    logs/                运行日志
```

## 已知限制

- **会限速**：B 站接口对连续请求敏感，清单与下载都需要间隔等待，属正常现象。
- **cookie 会过期**：过期后 `bili_kb_list` 会明确提示重新获取。
- **需要 CPU 时间**：6 线程下约 9 分钟/小时音频量；跑的时候电脑可正常使用。
- **只支持 B 站**：抖音需要另外的解析方式和 cookie。
- **内容语言以原声为准**：搬运号常出现中文标题 + 英文原声，插件会自动识别语言，不会强行套用中文。
- 仅用于个人学习整理，请勿二次分发抓取内容。

## 故障排查

| 现象 | 处理 |
|---|---|
| `无法启动 Python` | 在插件配置里指定 `python` 路径，或重跑 `assets/setup.ps1` |
| `Cookie 已失效` | 重新取 `SESSDATA` 覆盖 `cookies-bili.txt` |
| 大量 412 | 等几分钟再跑；插件已内置退避重试 |
| 某条被标记"待复核" | 看该文档头部的门禁原因，多半是音频质量或语言异常 |
