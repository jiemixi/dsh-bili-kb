"""每周同步：检查 B 站有没有新视频 -> 转写 -> 导入 DeepTutor。

用法: python sync.py [--dry-run]

读 bili-kb/sync.json 里的创作者列表；每个创作者一个本地库。
失败不抛异常，写报告到 logs/sync-<date>.log，并把摘要写到桌面。
"""
import json
import os
import subprocess
import sys
import time

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(WS, ".venv", "Scripts", "python.exe")
TOOLS = os.path.join(WS, "bili-kb")
CONF = os.path.join(TOOLS, "sync.json")
LOG_DIR = os.path.join(WS, "bili-kb", "logs")
REPORT = os.path.join(WS, "bili-kb", "同步报告.txt")
REPORT_DESKTOP = os.path.join(os.path.expanduser("~"), "Desktop", "B站知识库_同步报告.txt")


_LOG_FILE = os.environ.get("BILI_KB_LOG")


def _utf8_stdout():
    """定时任务里 stdout 是 GBK，输出中文会崩，这里强制 UTF-8。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    if _LOG_FILE:
        try:
            with open(_LOG_FILE, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass
    try:
        print(line, flush=True)
    except Exception:
        pass
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, "sync-%s.log" % time.strftime("%Y%m%d")), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(args, timeout=36000):
    r = subprocess.run(args, cwd=WS, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "") + (r.stderr or "")


def count_new_before(data_dir):
    p = os.path.join(data_dir, "jobs.jsonl")
    if not os.path.exists(p):
        return []
    known = {}
    for line in open(p, encoding="utf-8"):
        line = line.strip()
        if line:
            d = json.loads(line)
            known[d["bvid"]] = d
    return [d for d in known.values() if d.get("status") == "pending"]


def main():
    _utf8_stdout()
    dry = "--dry-run" in sys.argv
    conf = json.loads(open(CONF, encoding="utf-8").read())
    lines = []
    ok_all = True

    for c in conf["creators"]:
        name, mid, kb = c["name"], c["mid"], c.get("kb", c["name"])
        data_dir = os.path.join(TOOLS, name)
        log("== 检查 %s ==" % name)

        # 1) 拉清单（增量，已存在的不会重复）
        code, out = run([PY, os.path.join(TOOLS, "bili_kb.py"),
                         "--data", data_dir, "--cookie", os.path.join(WS, "cookies-bili.txt"),
                         "--ytdlp", os.path.join(WS, ".venv", "Scripts", "yt-dlp.exe"),
                         "--model", os.path.join(WS, "models", "faster-whisper-small"),
                         "--threads", str(conf.get("threads", 8)),
                         "--device", conf.get("device", "cpu"),
                         "--compute-type", conf.get("computeType", "int8"),
                         "list", "--mid", mid])
        if code != 0:
            ok_all = False
            log("清单失败: " + out.strip()[-300:])
            lines.append("❌ %s 拉清单失败（cookie 可能过期）" % name)
            continue
        log(out.strip().splitlines()[-1] if out.strip() else "清单完成")

        pending = count_new_before(data_dir)
        log("待处理: %d 条" % len(pending))
        if not pending:
            lines.append("✅ %s 没有新视频" % name)
            continue

        if dry:
            lines.append("（演练）%s 有 %d 条新视频待处理" % (name, len(pending)))
            continue

        # 2) 转写
        code, out = run([PY, os.path.join(TOOLS, "bili_kb.py"),
                         "--data", data_dir, "--cookie", os.path.join(WS, "cookies-bili.txt"),
                         "--ytdlp", os.path.join(WS, ".venv", "Scripts", "yt-dlp.exe"),
                         "--model", os.path.join(WS, "models", "faster-whisper-small"),
                         "--threads", str(conf.get("threads", 8)),
                         "--device", conf.get("device", "cpu"),
                         "--compute-type", conf.get("computeType", "int8"),
                         "run", "--limit", "200"])
        if code != 0:
            ok_all = False
            log("转写失败: " + out.strip()[-300:])
            lines.append("⚠️ %s 转写部分失败" % name)
        else:
            log(out.strip().splitlines()[-1] if out.strip() else "转写完成")

        # 3) 导入 DeepTutor
        code, out = run([PY, os.path.join(TOOLS, "dt_import.py"), "--root", data_dir, "--kb", kb])
        if code != 0:
            ok_all = False
            log("导入失败: " + out.strip()[-300:])
            lines.append("⚠️ %s 导入 DeepTutor 失败（DeepTutor 可能没开）" % name)
        else:
            tail = " | ".join([l for l in out.strip().splitlines() if "待导入" in l or "导入完成" in l])
            log(tail or out.strip()[-200:])
            lines.append("✅ %s 新增 %d 条并已导入" % (name, len(pending)))

    summary = "\n".join([
        "B站知识库同步报告",
        "时间: " + time.strftime("%Y-%m-%d %H:%M"),
        "",
    ] + lines + ["", "状态: " + ("全部正常" if ok_all else "有失败项，见 logs/sync-*.log")])

    try:
        with open(REPORT, "w", encoding="utf-8") as f:
            f.write(summary + "\n")
        log("报告已写入: " + REPORT)
    except Exception as e:
        log("写报告失败: %s" % e)
    try:
        with open(REPORT_DESKTOP, "w", encoding="utf-8") as f:
            f.write(summary + "\n")
        log("报告已复制到桌面")
    except Exception as e:
        log("桌面不可写（正常，沙箱限制），报告在工作区: %s" % REPORT)
    log("同步结束")
    print(summary, flush=True)


if __name__ == "__main__":
    main()
