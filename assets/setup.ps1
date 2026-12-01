# B站视频知识库 - 环境初始化（只需运行一次）
# 作用：创建 Python 虚拟环境、安装 yt-dlp 与 faster-whisper、下载转写模型。
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$root = if ($env:DSH_HOME) { Join-Path $env:DSH_HOME 'bili-kb' } else { Join-Path $env:USERPROFILE '.dsh\bili-kb' }
$venv = Join-Path $root 'venv'
$py   = Join-Path $venv 'Scripts\python.exe'
$modelDir = Join-Path $root 'models\faster-whisper-small'

Write-Host "数据目录: $root" -ForegroundColor Cyan
New-Item -ItemType Directory -Force -Path $root | Out-Null

# 1) 找 Python
$pyCmd = $null
foreach ($c in @('python', 'py')) {
  $p = Get-Command $c -ErrorAction SilentlyContinue
  if ($p) { $pyCmd = $p.Source; break }
}
if (-not $pyCmd) {
  Write-Host "没有找到 Python。请先安装 Python 3.10+（安装时勾选 Add to PATH）。" -ForegroundColor Red
  Read-Host "按回车关闭"
  exit 1
}

# 2) 建虚拟环境
if (-not (Test-Path $py)) {
  Write-Host "创建虚拟环境..." -ForegroundColor Yellow
  if ($pyCmd -like '*\py.exe') { & $pyCmd -3 -m venv $venv } else { & $pyCmd -m venv $venv }
}

# 3) 装依赖（走清华镜像）
Write-Host "安装依赖（约 200MB，几分钟）..." -ForegroundColor Yellow
& $py -m pip install -q --upgrade pip
& $py -m pip install -q --timeout 30 --retries 2 -i https://pypi.tuna.tsinghua.edu.cn/simple yt-dlp faster-whisper

# 4) 下载模型（走国内模型站，比 HuggingFace 快很多）
New-Item -ItemType Directory -Force -Path $modelDir | Out-Null
$files = @('config.json', 'tokenizer.json', 'vocabulary.txt', 'model.bin')
foreach ($f in $files) {
  $dst = Join-Path $modelDir $f
  if ((Test-Path $dst) -and (Get-Item $dst).Length -gt 0) { Write-Host "跳过 $f" -ForegroundColor DarkGray; continue }
  $url = "https://modelscope.cn/api/v1/models/pengzhendong/faster-whisper-small/repo?Revision=master&FilePath=$f"
  Write-Host "下载 $f ..." -ForegroundColor Yellow
  Invoke-WebRequest -Uri $url -OutFile $dst -UseBasicParsing
}

# 5) 准备 cookie 占位
$ck = Join-Path $root 'cookies-bili.txt'
if (-not (Test-Path $ck)) {
  Set-Content -Path $ck -Value "" -Encoding ASCII
  Write-Host "已创建 $ck —— 请把浏览器里的 SESSDATA 粘贴进去（只放值，不要 'SESSDATA=' 前缀）。" -ForegroundColor Green
}

Write-Host ""
Write-Host "完成。可以回到 DSH 说：用 bili_kb_doctor 检查环境" -ForegroundColor Green
Read-Host "按回车关闭"
