import { spawn } from 'node:child_process'
import { appendFileSync, existsSync, mkdirSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

export const name = 'bili-kb'
export const inject = ['tools']

// dsh-tools 随 DSH 安装分发，但不在插件自己的 node_modules 里。
// 依次尝试：包名解析 -> DSH_INSTALL_DIR -> 可执行文件旁 resources/app.asar -> 常见 npm 布局。
async function loadDefineTool() {
  try {
    const mod = await import('@deepseek-ai/dsh-tools')
    if (mod.defineTool) return mod.defineTool
  } catch {}

  const roots = []
  const push = (base) => { if (base) roots.push(path.resolve(base)) }
  push(process.env.DSH_INSTALL_DIR && path.join(process.env.DSH_INSTALL_DIR, '..'))
  const exeDir = path.dirname(process.execPath)
  push(path.join(exeDir, 'resources', 'app.asar', 'dsh', 'node_modules', '@deepseek-ai'))
  push(path.join(exeDir, 'resources', 'app', 'dsh', 'node_modules', '@deepseek-ai'))
  push(path.join(exeDir, '..', 'lib', 'node_modules', '@deepseek-ai'))
  push(path.join(exeDir, '..', 'node_modules', '@deepseek-ai'))
  for (const base of roots) {
    const candidate = path.join(base, 'dsh-tools', 'lib', 'index.js')
    try {
      if (!existsSync(candidate)) continue
      const mod = await import(pathToFileURL(candidate).href)
      if (mod.defineTool) return mod.defineTool
    } catch {}
  }
  throw new Error('无法加载 @deepseek-ai/dsh-tools（defineTool）。已尝试: ' + roots.join(' | '))
}

const defineTool = await loadDefineTool()

// 注册前校验：缺 name / description 的工具直接让插件导入失败，
// 绝不把 undefined 塞进 request/header 拖垮所有会话。
function safeDefineTool(def) {
  if (!def || typeof def !== 'object') throw new Error('bili-kb: 工具定义无效')
  if (typeof def.name !== 'string' || !def.name.trim()) {
    throw new Error('bili-kb: 工具定义缺少 name 字段，拒绝加载插件')
  }
  if (typeof def.description !== 'string' || !def.description.trim()) {
    throw new Error('bili-kb: 工具 ' + def.name + ' 缺少 description')
  }
  if (!def.parameters || typeof def.parameters !== 'object') {
    throw new Error('bili-kb: 工具 ' + def.name + ' 缺少 parameters')
  }
  // 深层检查：schema 里不允许出现函数或 undefined，否则会污染 request/header
  const walk = (v, pathStr) => {
    if (v === undefined) throw new Error('bili-kb: 工具 ' + def.name + ' 的 ' + pathStr + ' 是 undefined')
    if (typeof v === 'function') throw new Error('bili-kb: 工具 ' + def.name + ' 的 ' + pathStr + ' 是函数')
    if (v && typeof v === 'object') {
      for (const k of Object.keys(v)) walk(v[k], pathStr + '.' + k)
    }
  }
  walk(def.parameters, 'parameters')
  walk(def.output && def.output.schema, 'output.schema')
  try {
    JSON.stringify(def.parameters)
    JSON.stringify(def.output && def.output.schema)
  } catch (e) {
    throw new Error('bili-kb: 工具 ' + def.name + ' 的 schema 无法序列化: ' + e.message)
  }
  return defineTool(def)
}

const HERE = path.dirname(fileURLToPath(import.meta.url))
const SCRIPT = path.join(HERE, 'assets', 'bili_kb.py')

function dshHome() {
  return process.env.DSH_HOME || path.join(homedir(), '.dsh')
}

function dataRoot(config) {
  return path.resolve(config?.dataRoot || path.join(process.cwd(), 'bili-kb'))
}

// 用户可在 <dataRoot>/config.json 里覆盖默认路径，无需改动插件本体。
function effectiveConfig(config) {
  const base = { ...(config || {}) }
  try {
    const file = path.join(dataRoot(config), 'config.json')
    if (existsSync(file)) {
      const text = readFileSync(file, 'utf8').replace(/^\uFEFF/, '')
      const local = JSON.parse(text)
      for (const k of Object.keys(local)) {
        if (base[k] === undefined || base[k] === null || base[k] === '') base[k] = local[k]
      }
      base.__fromFile = file
    }
  } catch {}
  return base
}

function pickPython(config) {
  if (config?.python) return config.python
  const venv = path.join(dataRoot(config), 'venv', 'Scripts', 'python.exe')
  return existsSync(venv) ? venv : 'python'
}

function pickYtdlp(config) {
  if (config?.ytdlp) return config.ytdlp
  const venvYtdlp = path.join(dataRoot(config), 'venv', 'Scripts', 'yt-dlp.exe')
  return existsSync(venvYtdlp) ? venvYtdlp : 'yt-dlp'
}

function modelDir(config) {
  return path.resolve(config?.modelDir || path.join(dataRoot(config), 'models', 'faster-whisper-small'))
}

function cookieFile(config) {
  return path.resolve(config?.cookieFile || path.join(dataRoot(config), 'cookies-bili.txt'))
}

function baseArgs(config, name) {
  const args = [
    SCRIPT,
    '--data', path.join(dataRoot(config), name),
    '--cookie', cookieFile(config),
    '--model', modelDir(config),
    '--ytdlp', pickYtdlp(config),
    '--threads', String(config?.threads || 6),
    '--device', String(config?.device || 'cpu'),
    '--compute-type', String(config?.computeType || 'int8'),
  ]
  return args
}

function runBlocking(config, argv, timeoutMs = 600000) {
  return new Promise((resolve, reject) => {
    const child = spawn(pickPython(config), argv, {
      cwd: dataRoot(config),
      windowsHide: true,
      env: { ...process.env, PYTHONIOENCODING: 'utf-8' },
    })
    let out = ''
    let err = ''
    const timer = setTimeout(() => {
      child.kill()
      reject(new Error('命令超时（' + Math.round(timeoutMs / 1000) + ' 秒）。可改用后台任务。'))
    }, timeoutMs)
    child.stdout.on('data', (d) => { out += d.toString('utf8') })
    child.stderr.on('data', (d) => { err += d.toString('utf8') })
    child.on('error', (e) => {
      clearTimeout(timer)
      reject(new Error('无法启动 Python（' + pickPython(config) + '）：' + e.message + '\n请先在插件设置里配置 python 路径，或运行 assets/setup.ps1 初始化环境。'))
    })
    child.on('close', (code) => {
      clearTimeout(timer)
      if (code === 0) resolve((out + err).trim() || '(无输出)')
      else reject(new Error('脚本退出码 ' + code + '\n' + (err || out).slice(-2000)))
    })
  })
}

function cfgFor(config, args) {
  const root = args && args.dataRoot
  const base = root ? { ...config, dataRoot: path.resolve(root) } : config
  return effectiveConfig(base)
}

export function apply(ctx, rawConfig) {
  const config = effectiveConfig(rawConfig)
  ctx.tools.register(safeDefineTool({
    name: 'bili_kb_list',
    description: '拉取一个 B 站 UP 主的完整视频清单并写入本地任务库（需要 cookies-bili.txt）。参数 mid 是空间链接 space.bilibili.com/<mid> 里的数字。',
    parameters: {
      mid: { type: 'string', required: true, description: 'UP 主的 mid，例如空间链接里的 3546581580122806' },
      name: { type: 'string', required: true, description: '本地库名，用作目录名，例如 AliAbdaal' },
      dataRoot: { type: 'string', description: '可选：数据目录，默认是当前工作目录下的 bili-kb' },
    },
    output: {
      schema: { type: 'string' },
      render: (_a, v) => [{ type: 'text', text: v }],
    },
    async execute(args) {
      const cfg = cfgFor(config, args)
      mkdirSync(path.join(dataRoot(cfg), args.name), { recursive: true })
      return runBlocking(cfg, baseArgs(cfg, args.name).concat(['list', '--mid', String(args.mid)]), 900000)
    },
  }))

  ctx.tools.register(safeDefineTool({
    name: 'bili_kb_run',
    description: '在后台启动转写任务：下载音频、检测语言、逐字转写、质量门禁、生成 Markdown。启动后立即返回，用 bili_kb_status 查看进度。',
    parameters: {
      name: { type: 'string', required: true, description: '库名（list 时用的那个）' },
      limit: { type: 'number', description: '本次最多处理多少条，默认 10' },
      dataRoot: { type: 'string', description: '可选：数据目录，默认是当前工作目录下的 bili-kb' },
    },
    output: {
      schema: { type: 'string' },
      render: (_a, v) => [{ type: 'text', text: v }],
    },
    async execute(args) {
      const cfg = cfgFor(config, args)
      const root = path.join(dataRoot(cfg), args.name)
      if (!existsSync(path.join(root, 'jobs.jsonl'))) {
        throw new Error('这个库还没有清单，先调用 bili_kb_list。')
      }
      mkdirSync(path.join(root, 'logs'), { recursive: true })
      const stamp = new Date().toISOString().replace(/[:.]/g, '-')
      const logFile = path.join(root, 'logs', 'run-' + stamp + '.log')
      const argv = baseArgs(cfg, args.name).concat(['run', '--limit', String(args.limit || 10)])
      // 用 wscript 转发：GUI 子系统，不会弹出黑色控制台窗口。
      const launcher = path.join(HERE, 'assets', 'hidden.vbs')
      const child = spawn('wscript.exe', [launcher, pickPython(cfg), ...argv], {
        cwd: dataRoot(cfg),
        detached: true,
        windowsHide: true,
        stdio: 'ignore',
        env: { ...process.env, PYTHONIOENCODING: 'utf-8', BILI_KB_LOG: logFile },
      })
      child.unref()
      appendFileSync(logFile, 'started pid=' + child.pid + '\n', 'utf8')
      return '后台任务已启动（pid ' + child.pid + '）。\n日志：' + logFile + '\n用 bili_kb_status 查看进度。'
    },
  }))

  ctx.tools.register(safeDefineTool({
    name: 'bili_kb_status',
    description: '查看某个库的进度与质量报告：已完成、待复核、排队中、失败各多少条，以及有问题的条目。',
    parameters: {
      name: { type: 'string', required: true, description: '库名' },
      dataRoot: { type: 'string', description: '可选：数据目录，默认是当前工作目录下的 bili-kb' },
    },
    output: {
      schema: { type: 'string' },
      render: (_a, v) => [{ type: 'text', text: v }],
    },
    async execute(args) {
      const cfg = cfgFor(config, args)
      return runBlocking(cfg, baseArgs(cfg, args.name).concat(['report']), 120000)
    },
  }))

  ctx.tools.register(safeDefineTool({
    name: 'bili_kb_sync',
    description: '增量同步：检查配置里的 UP 主是否有新视频，有就自动下载、转写、导入 DeepTutor。后台运行，结束时写报告到桌面。',
    parameters: {
      dataRoot: { type: 'string', description: '可选：数据目录，默认是当前工作目录下的 bili-kb' },
    },
    output: {
      schema: { type: 'string' },
      render: (_a, v) => [{ type: 'text', text: v }],
    },
    async execute(args) {
      const cfg = cfgFor(rawConfig, args)
      const root = dataRoot(cfg)
      const conf = path.join(root, 'sync.json')
      if (!existsSync(conf)) {
        throw new Error('缺少 sync.json（创作者列表），请先配置：' + conf)
      }
      const syncPy = path.join(root, 'sync.py')
      mkdirSync(path.join(root, 'logs'), { recursive: true })
      const stamp = new Date().toISOString().replace(/[:.]/g, '-')
      const logFile = path.join(root, 'logs', 'sync-' + stamp + '.log')
      const launcher = path.join(HERE, 'assets', 'hidden.vbs')
      const child = spawn('wscript.exe', [launcher, pickPython(cfg), syncPy], {
        cwd: path.dirname(root),
        detached: true,
        windowsHide: true,
        stdio: 'ignore',
        env: { ...process.env, PYTHONIOENCODING: 'utf-8', BILI_KB_LOG: logFile },
      })
      child.unref()
      appendFileSync(logFile, 'sync started pid=' + child.pid + '\n', 'utf8')
      return '同步已在后台启动。\n- 日志：' + logFile + '\n- 完成后报告在：' + path.join(root, '同步报告.txt')
    },
  }))

  ctx.tools.register(safeDefineTool({
    name: 'bili_kb_env_check',
    description: '环境自检：Python、yt-dlp、转写模型、cookie 文件是否就绪，并给出修复建议。',
    parameters: {
      dataRoot: { type: 'string', description: '可选：数据目录，默认是当前工作目录下的 bili-kb' },
    },
    output: {
      schema: { type: 'string' },
      render: (_a, v) => [{ type: 'text', text: v }],
    },
    async execute(args) {
      const config = cfgFor(rawConfig, args)
      const lines = []
      const py = pickPython(config)
      lines.push('python: ' + py + (py === 'python' ? '（PATH 中）' : existsSync(py) ? ' ✅' : ' ❌ 不存在'))
      const yt = pickYtdlp(config)
      lines.push('yt-dlp: ' + yt + (yt === 'yt-dlp' ? '（PATH 中）' : existsSync(yt) ? ' ✅' : ' ❌ 不存在'))
      const md = modelDir(config)
      lines.push('model : ' + md + (existsSync(path.join(md, 'model.bin')) ? ' ✅' : ' ❌ 缺少 model.bin'))
      const ck = cookieFile(config)
      let cookieState = '❌ 不存在'
      if (existsSync(ck)) {
        const v = readFileSync(ck, 'utf8').trim()
        cookieState = v.length > 20 ? '✅ 已配置（长度 ' + v.length + '）' : '⚠️ 内容过短，可能无效'
      }
      lines.push('cookie: ' + ck + ' ' + cookieState)
      lines.push('数据目录: ' + dataRoot(config))
      lines.push('')
      lines.push('若缺依赖：运行插件目录下 assets/setup.ps1（会创建 venv、安装 yt-dlp 与 faster-whisper、下载模型）。')
      return lines.join('\n')
    },
  }))
}
