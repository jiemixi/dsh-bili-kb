"""把新生成的 Markdown 增量导入 DeepTutor 知识库。

- 自动发现 DeepTutor 后端端口（它每次启动端口会变）
- 用 dt_imported.jsonl 记录已导入文件，只传新增/变更的
- 失败自动重试（索引器忙时会报 worker owns）

用法:
  python dt_import.py --root bili-kb/AliAbdaal --kb AliAbdaal [--dry-run]
"""
import argparse
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import time
import urllib.request
from urllib.parse import quote


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def listening_ports():
    """列出本机 python 进程监听的端口。"""
    ports = set()
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    except Exception:
        return []
    pids = set()
    try:
        ps = subprocess.run(["powershell", "-NoProfile", "-Command",
                             "(Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
                             "Where-Object { $_.CommandLine -match 'deeptutor' }).ProcessId"],
                            capture_output=True, text=True).stdout
        pids = {line.strip() for line in ps.splitlines() if line.strip().isdigit()}
    except Exception:
        pass
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[0] == "TCP" and parts[3] == "LISTENING":
            if not pids or parts[4] in pids:
                ports.add(parts[1].split(":")[-1])
    return sorted(ports)


def find_base():
    env = os.environ.get("DEEPTUTOR_BASE")
    if env:
        return env.rstrip("/")
    for port in listening_ports():
        base = "http://127.0.0.1:%s" % port
        try:
            with urllib.request.urlopen(base + "/openapi.json", timeout=3) as r:
                spec = json.loads(r.read().decode())
            if any("knowledge-bases" in p for p in spec.get("paths", {})):
                return base
        except Exception:
            continue
    raise SystemExit("没找到 DeepTutor（请确认它已经打开）")


def multipart(fields, files):
    boundary = "----dsh" + str(int(time.time() * 1000))
    parts = []
    for k, v in fields.items():
        parts.append(("--" + boundary).encode())
        parts.append(('Content-Disposition: form-data; name="%s"' % k).encode())
        parts.append(b"")
        parts.append(str(v).encode("utf-8"))
    for path in files:
        name = os.path.basename(path)
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        parts.append(("--" + boundary).encode())
        parts.append(('Content-Disposition: form-data; name="files"; filename="%s"' % name).encode())
        parts.append(("Content-Type: %s" % ctype).encode())
        parts.append(b"")
        with open(path, "rb") as f:
            parts.append(f.read())
    parts.append(("--" + boundary + "--").encode())
    return b"\r\n".join(parts), "multipart/form-data; boundary=" + boundary


def call(base, path, fields=None, files=None):
    body, ctype = multipart(fields or {}, files or [])
    req = urllib.request.Request(base + path, data=body, method="POST",
                                 headers={"Content-Type": ctype})
    with urllib.request.urlopen(req, timeout=600) as r:
        raw = r.read().decode("utf-8", "replace")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def sig(path):
    st = os.stat(path)
    h = hashlib.md5()
    with open(path, "rb") as f:
        h.update(f.read(65536))
    return "%s:%d:%s" % (os.path.basename(path), st.st_size, h.hexdigest()[:12])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=os.path.join("bili-kb", "AliAbdaal"))
    ap.add_argument("--kb", default="AliAbdaal")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    docs_dir = os.path.join(args.root, "docs")
    state_path = os.path.join(args.root, "dt_imported.jsonl")
    state = {}
    if os.path.exists(state_path):
        for line in open(state_path, encoding="utf-8"):
            line = line.strip()
            if line:
                try:
                    d = json.loads(line)
                    state[d["sig"]] = d
                except Exception:
                    pass

    pending = []
    for name in sorted(os.listdir(docs_dir)):
        if not name.endswith(".md"):
            continue
        path = os.path.join(docs_dir, name)
        s = sig(path)
        if s not in state:
            pending.append((path, s))

    log("待导入 %d 个（已导入 %d 个）" % (len(pending), len(state)))
    if not pending:
        return
    if args.dry_run:
        for p, _ in pending[:10]:
            log("  将上传: " + os.path.basename(p))
        return

    base = find_base()
    log("DeepTutor 接口: " + base)

    chunk = 8
    ok = 0
    for i in range(0, len(pending), chunk):
        batch = pending[i:i + chunk]
        for attempt in range(3):
            try:
                res = call(base, "/api/knowledge-bases/%s/upload" % quote(args.kb),
                           {"rag_provider": "llamaindex"}, [p for p, _ in batch])
                if isinstance(res, dict) and "files" in res:
                    for p, s in batch:
                        state[s] = {"sig": s, "file": os.path.basename(p),
                                    "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
                    ok += len(batch)
                    with open(state_path + ".tmp", "w", encoding="utf-8") as f:
                        for k in state:
                            f.write(json.dumps(state[k], ensure_ascii=False) + "\n")
                    os.replace(state_path + ".tmp", state_path)
                    log("  批次 %d: 上传 %d 个" % (i // chunk + 1, len(batch)))
                else:
                    log("  批次 %d: 返回异常 %s" % (i // chunk + 1, str(res)[:120]))
                break
            except Exception as e:
                wait = 20 * (attempt + 1)
                log("  批次 %d 失败(%s)，%ds 后重试" % (i // chunk + 1, str(e)[:80], wait))
                time.sleep(wait)
        time.sleep(2)

    log("导入完成: 成功 %d 个" % ok)


if __name__ == "__main__":
    main()
