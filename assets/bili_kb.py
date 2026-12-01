#!/usr/bin/env python
"""Bilibili 博主视频 -> 文字知识库 流水线（按需运行，无常驻进程）。

子命令:
  list    拉取 UP 主全部视频清单（wbi 签名 + 限速 + 断点缓存）
  run     逐条下载音频 -> 检测语言 -> 转写 -> 质量门禁 -> 生成 Markdown
  report  输出状态汇总

设计要点:
  * 每条视频独立 try/except，单条失败不影响整批
  * 状态存 jobs.jsonl（原子写入），断点可续
  * 质量门禁：语言置信度、时长覆盖率、乱码比、复读率、文本密度
  * 所有写盘走 .tmp + os.replace
"""
import argparse
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime

MIXIN_TAB = [46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49, 33, 9, 42, 19,
             29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40, 61, 26, 17, 0, 1, 60, 51, 30, 4,
             22, 25, 54, 21, 56, 59, 6, 63, 57, 62, 11, 36, 20, 34, 44, 52]
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BAD_FS = re.compile(r'[\\/:*?"<>|\r\n]')


def log(msg):
    print("[%s] %s" % (datetime.now().strftime("%H:%M:%S"), msg), flush=True)


def atomic_write(path, text):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def load_jobs(path):
    jobs = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    j = json.loads(line)
                    jobs[j["bvid"]] = j
                except Exception:
                    pass
    return jobs


def save_jobs(path, jobs):
    lines = [json.dumps(jobs[k], ensure_ascii=False) for k in sorted(jobs)]
    atomic_write(path, "\n".join(lines) + "\n")


# ---------------------------------------------------------------- bilibili api
def http_json(url, cookie="", tries=5, base_wait=5):
    last = None
    for i in range(tries):
        headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/",
                   "Accept": "application/json"}
        if cookie:
            headers["Cookie"] = cookie
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            wait = base_wait * (i + 1)
            log("  请求失败(%s)，%ds 后重试 %d/%d" % (getattr(e, "code", e), wait, i + 1, tries))
            time.sleep(wait)
    raise last


def read_cookie(path):
    """支持两种格式：纯 SESSDATA 值，或浏览器导出的 Netscape cookies.txt。"""
    if not os.path.exists(path):
        raise SystemExit("找不到 cookie 文件: %s" % path)
    text = open(path, encoding="utf-8", errors="ignore").read()
    if "\t" in text or "HttpOnly" in text:
        m = re.search(r"SESSDATA\s+(\S+)", text)
        if m:
            return m.group(1).strip()
    return text.strip()


def wbi_sign(img, sub, params):
    mixin = "".join((img + sub)[i] for i in MIXIN_TAB)[:32]
    params = dict(params)
    params["wts"] = int(time.time())
    clean = []
    for k, v in sorted(params.items()):
        v = "".join(ch for ch in str(v) if ch not in "!'()*")
        clean.append((k, v))
    q = urllib.parse.urlencode(clean)
    params["w_rid"] = hashlib.md5((q + mixin).encode()).hexdigest()
    return urllib.parse.urlencode(sorted(params.items()))


def cmd_list(args):
    sess = read_cookie(args.cookie)
    spi = http_json("https://api.bilibili.com/x/frontend/finger/spi")
    b3 = (spi.get("data") or {}).get("b_3", "")
    cookie = "SESSDATA=%s; buvid3=%s; b_nut=%d" % (sess, b3, int(time.time()) - 86400)

    nav = http_json("https://api.bilibili.com/x/web-interface/nav", cookie)
    data = nav.get("data") or {}
    if not data.get("isLogin"):
        raise SystemExit("Cookie 已失效（未登录）。请重新从浏览器取 SESSDATA 写入 %s" % args.cookie)
    log("登录态有效: %s" % data.get("uname"))

    img = data["wbi_img"]["img_url"].rsplit("/", 1)[-1].split(".")[0]
    sub = data["wbi_img"]["sub_url"].rsplit("/", 1)[-1].split(".")[0]

    os.makedirs(args.data, exist_ok=True)
    jobs_path = os.path.join(args.data, "jobs.jsonl")
    jobs = load_jobs(jobs_path)

    total, page = None, 1
    added = 0
    while page <= 20:
        q = wbi_sign(img, sub, {"mid": args.mid, "ps": 50, "pn": page,
                                "order": "pubdate", "platform": "web", "web_location": 1550101})
        d = http_json("https://api.bilibili.com/x/space/wbi/arc/search?" + q, cookie)
        body = d.get("data") or {}
        if total is None:
            total = (body.get("page") or {}).get("count")
            log("官方视频总数: %s" % total)
        vlist = (body.get("list") or {}).get("vlist", []) or []
        if not vlist:
            break
        for v in vlist:
            bvid = v.get("bvid")
            if not bvid or bvid in jobs:
                continue
            jobs[bvid] = {
                "bvid": bvid, "title": v.get("title", ""), "secs": parse_len(v.get("length")),
                "created": v.get("created", 0), "status": "pending", "attempts": 0,
            }
            added += 1
        save_jobs(jobs_path, jobs)
        log("  第 %d 页: %d 条（累计 %d）" % (page, len(vlist), len(jobs)))
        if total and len(jobs) >= total:
            break
        page += 1
        time.sleep(3 + (2 if page % 3 == 0 else 0))

    log("清单完成: 新增 %d 条，库内共 %d 条" % (added, len(jobs)))


def parse_len(s):
    try:
        secs = 0
        for p in str(s or "0:0").split(":"):
            secs = secs * 60 + int(p)
        return secs
    except Exception:
        return 0


# ---------------------------------------------------------------- download
def ffmpeg_exe():
    v = os.environ.get("BILI_KB_FFMPEG")
    if v:
        return v
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def audio_path(args, bvid):
    """找到该视频的音频；多分P（bvid_p1.m4a ...）时合并成一个。"""
    d = os.path.join(args.data, "audio")
    if not os.path.isdir(d):
        return None
    cands = sorted(
        os.path.join(d, f) for f in os.listdir(d)
        if f.startswith(bvid) and f.endswith((".m4a", ".webm", ".mp3", ".wav", ".mp4"))
    )
    cands = [c for c in cands if os.path.getsize(c) > 0]
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0]
    merged = os.path.join(d, bvid + ".m4a")
    if os.path.exists(merged) and os.path.getsize(merged) > 0:
        return merged
    lst = os.path.join(d, bvid + ".txt")
    with open(lst, "w", encoding="utf-8") as f:
        for c in cands:
            f.write("file '%s'\n" % c.replace("'", "'\\''"))
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-f", "concat",
                        "-safe", "0", "-i", lst, "-c", "copy", merged],
                       capture_output=True, text=True)
    if r.returncode != 0 or not os.path.exists(merged):
        log("  多分P合并失败，改用第一个分P")
        return cands[0]
    log("  多分P已合并: %d 个 -> %.1f MB" % (len(cands), os.path.getsize(merged) / 1e6))
    return merged


def download_audio(args, job):
    os.makedirs(os.path.join(args.data, "audio"), exist_ok=True)
    out_tpl = os.path.join(args.data, "audio", "%(id)s.%(ext)s")
    url = "https://www.bilibili.com/video/" + job["bvid"]
    cmd = [args.ytdlp, "--ignore-config", "--no-warnings", "--no-progress",
           "--cookies", args.cookie,
           "--add-header", "User-Agent: " + UA,
           "--add-header", "Referer: https://www.bilibili.com/",
           "--socket-timeout", "25", "--retries", "3",
           "-f", "30232/30216/ba", "-o", out_tpl, url]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    p = audio_path(args, job["bvid"])
    if not p:
        raise RuntimeError("下载失败: %s" % (r.stderr or r.stdout or "")[-300:])
    return p


# ---------------------------------------------------------------- transcribe
_MODEL = None


def _enable_cuda_dlls():
    """Windows: 让 ctranslate2 找到 nvidia pip 包里的 CUDA 库。"""
    if os.name != "nt":
        return
    try:
        import site
        root = os.path.join(site.getsitepackages()[0], "nvidia")
        for sub in ("cublas", "cudnn"):
            for b in glob.glob(os.path.join(root, sub, "bin")):
                try:
                    os.add_dll_directory(b)
                except Exception:
                    pass
                os.environ["PATH"] = b + os.pathsep + os.environ["PATH"]
    except Exception:
        pass


def get_model(model_dir, threads, device="cpu", compute_type="int8"):
    global _MODEL
    if _MODEL is None:
        from faster_whisper import WhisperModel
        if device == "cuda":
            _enable_cuda_dlls()
            try:
                _MODEL = WhisperModel(model_dir, device="cuda", compute_type=compute_type,
                                      cpu_threads=threads, num_workers=1)
                return _MODEL
            except Exception as e:
                log("GPU 初始化失败(%s)，回退 CPU" % str(e)[:120])
        _MODEL = WhisperModel(model_dir, device="cpu", compute_type="int8",
                              cpu_threads=threads, num_workers=1)
    return _MODEL


def detect_language(model, audio):
    segs, info = model.transcribe(audio, language=None, beam_size=1,
                                  clip_timestamps="0,60", vad_filter=True)
    for _ in segs:
        pass
    return info.language, float(info.language_probability)


def transcribe(model, audio, lang):
    segs, info = model.transcribe(
        audio, language=lang, beam_size=5, vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,
    )
    rows = []
    for s in segs:
        rows.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()})
    return rows, info


# ---------------------------------------------------------------- quality gate
GOOD_CHARS = re.compile(r"[\u4e00-\u9fffA-Za-z0-9\u3000-\u303f\uff00-\uffef,.!?;:'\"()\[\]\-—…\s]")


def quality_check(rows, duration, lang, prob):
    issues = []
    if not rows:
        return ["完全无内容"]
    if prob < 0.90:
        issues.append("语言置信度低 %.2f(%s)" % (prob, lang))
    coverage = rows[-1]["end"] / duration if duration else 0
    if coverage < 0.85:
        issues.append("时长覆盖率仅 %.0f%%" % (coverage * 100))
    text = "".join(r["text"] for r in rows)
    if text:
        bad = len([c for c in text if not GOOD_CHARS.match(c)])
        ratio = bad / len(text)
        if ratio > 0.02:
            issues.append("异常字符 %.0f%%" % (ratio * 100))
        cpm = len(text) / max(duration / 60, 1)
        if cpm < 80:
            issues.append("文本密度偏低 %.0f 字/分钟" % cpm)
    if len(rows) > 5:
        dup = sum(1 for i in range(1, len(rows)) if rows[i]["text"] == rows[i - 1]["text"])
        if dup / len(rows) > 0.3:
            issues.append("复读率 %.0f%%" % (dup / len(rows) * 100))
    return issues


# ---------------------------------------------------------------- build doc
def ts(sec):
    m, s = divmod(int(sec), 60)
    h, m = divmod(m, 60)
    return "%d:%02d:%02d" % (h, m, s) if h else "%02d:%02d" % (m, s)


def build_doc(args, job, rows, meta, issues):
    date = time.strftime("%Y-%m-%d", time.localtime(job.get("created", 0)))
    title = job.get("title") or job["bvid"]
    fname = "%s_%s.md" % (date, BAD_FS.sub("_", title)[:60])
    path = os.path.join(args.data, "docs", fname)
    os.makedirs(os.path.dirname(path), exist_ok=True)

    status = "✅ 通过" if not issues else "⚠️ 待复核"
    head = [
        "# %s" % title, "",
        "- **视频**：https://www.bilibili.com/video/%s" % job["bvid"],
        "- **发布**：%s" % date,
        "- **时长**：%.1f 分钟" % (job.get("secs", 0) / 60),
        "- **音频语言**：%s（置信度 %.2f）" % (meta["lang"], meta["prob"]),
        "- **转写**：faster-whisper-small / %d 线程 / %.1f 倍实时" % (args.threads, meta["speed"]),
        "- **质量门禁**：%s%s" % (status, "" if not issues else " — " + "；".join(issues)),
        "", "---", "", "## 完整转录", "",
    ]
    body = "\n\n".join("[%s] %s" % (ts(r["start"]), r["text"]) for r in rows)
    atomic_write(path, "\n".join(head) + body + "\n")
    return path


# ---------------------------------------------------------------- run
def cmd_run(args):
    jobs_path = os.path.join(args.data, "jobs.jsonl")
    if not os.path.exists(jobs_path):
        raise SystemExit("没有清单，先执行 list")
    jobs = load_jobs(jobs_path)
    todo = [j for j in jobs.values() if j["status"] in ("pending", "downloaded", "failed")]
    todo.sort(key=lambda j: j.get("created", 0), reverse=True)
    if args.limit:
        todo = todo[:args.limit]
    if not todo:
        log("没有待处理任务")
        return
    log("本次处理 %d 条（线程 %d）" % (len(todo), args.threads))

    ok = warn = fail = 0
    for i, job in enumerate(todo, 1):
        log("[%d/%d] %s %s" % (i, len(todo), job["bvid"], (job["title"] or "")[:32]))
        try:
            audio = audio_path(args, job["bvid"])
            if not audio:
                audio = download_audio(args, job)
                job["status"] = "downloaded"
                save_jobs(jobs_path, jobs)
                log("  音频就绪 %.1f MB" % (os.path.getsize(audio) / 1e6))
                time.sleep(args.wait)

            model = get_model(args.model, args.threads, args.device, args.compute_type)
            t0 = time.time()
            lang, prob = detect_language(model, audio)
            log("  语言 %s (%.2f)" % (lang, prob))
            rows, info = transcribe(model, audio, lang)
            speed = info.duration / max(time.time() - t0, 0.1)
            issues = quality_check(rows, info.duration, lang, prob)
            no_speech = issues == ["完全无内容"]
            doc = build_doc(args, job, rows, {"lang": lang, "prob": prob, "speed": speed}, issues)
            job["status"] = "skip" if no_speech else ("warn" if issues else "done")
            job["doc"] = os.path.basename(doc)
            job["issues"] = issues
            job["duration"] = round(info.duration, 1)
            save_jobs(jobs_path, jobs)
            if issues:
                warn += 1
                log("  ⚠️ 生成 %s（%s）" % (os.path.basename(doc), "；".join(issues)))
            else:
                ok += 1
                log("  ✅ 生成 %s（%.1fx 实时）" % (os.path.basename(doc), speed))
        except Exception as e:
            job["attempts"] = job.get("attempts", 0) + 1
            job["last_error"] = str(e)[:300]
            job["status"] = "failed" if job["attempts"] >= 3 else "pending"
            save_jobs(jobs_path, jobs)
            fail += 1
            log("  ❌ 失败(%d/3): %s" % (job["attempts"], str(e)[:160]))
        time.sleep(2)

    log("本轮结束: 成功 %d / 待复核 %d / 失败 %d" % (ok, warn, fail))


def cmd_report(args):
    jobs_path = os.path.join(args.data, "jobs.jsonl")
    jobs = load_jobs(jobs_path)
    buckets = {}
    for j in jobs.values():
        buckets.setdefault(j["status"], []).append(j)
    log("库内共 %d 条" % len(jobs))
    for k in ("done", "warn", "pending", "downloaded", "failed"):
        rows = buckets.get(k, [])
        log("  %-11s %d" % (k, len(rows)))
        if k in ("warn", "failed"):
            for j in rows[:10]:
                why = "；".join(j.get("issues") or []) or (j.get("last_error") or "")
                log("     - %s %s | %s" % (j["bvid"], (j["title"] or "")[:26], why[:90]))


def main():
    # 后台运行时把输出写进日志文件（由插件通过 BILI_KB_LOG 指定）
    log_path = os.environ.get("BILI_KB_LOG")
    if log_path:
        try:
            os.makedirs(os.path.dirname(log_path), exist_ok=True)
            _fh = open(log_path, "a", encoding="utf-8", buffering=1)
            sys.stdout = _fh
            sys.stderr = _fh
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="bili-kb")
    ap.add_argument("--cookie", default="cookies-bili.txt")
    ap.add_argument("--ytdlp", default=".venv/Scripts/yt-dlp.exe")
    ap.add_argument("--model", default="models/faster-whisper-small")
    ap.add_argument("--threads", type=int, default=6)
    ap.add_argument("--device", default="cpu", help="cpu 或 cuda")
    ap.add_argument("--compute-type", default="int8")
    ap.add_argument("--wait", type=float, default=5, help="每条之间的等待秒数")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list"); p.add_argument("--mid", required=True); p.set_defaults(func=cmd_list)
    p = sub.add_parser("run"); p.add_argument("--limit", type=int, default=0); p.set_defaults(func=cmd_run)
    p = sub.add_parser("report"); p.set_defaults(func=cmd_report)
    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

