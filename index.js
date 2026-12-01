import { existsSync, readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const packageRoot = dirname(fileURLToPath(import.meta.url))
const scriptsDir = resolve(packageRoot, 'scripts')
const presetsDir = resolve(packageRoot, 'presets')
const venvPy = process.platform === 'win32'
  ? join(homedir(), '.scansci-pdf', 'venv', 'Scripts', 'python.exe')
  : join(homedir(), '.scansci-pdf', 'venv', 'bin', 'python')
const pyHint = existsSync(venvPy) ? venvPy : 'python3 (需 Python 3.11+，建议先运行 scripts/setup_kit.py)'

const RUNTIME_NOTE =
  `> **Literature-Rescue 安装根目录**：\`${packageRoot}\`\n` +
  `> - 可复用脚本目录：\`${scriptsDir}\`\n` +
  `> - 本地学校私有预设目录：\`${presetsDir}\`（优先读取 \`my_school.local.json\`，不提交 Git）\n` +
  `> - 推荐 Python 3.11+ 解释器：\`${pyHint}\`（避开 Windows Store 占位 \`python\`）\n\n`

const DEFAULT_SKILLS = [
  { name: 'literature-rescue-triage', file: './skills/literature-rescue-triage/SKILL.md' },
  { name: 'literature-rescue-execute', file: './skills/literature-rescue-execute/SKILL.md' },
  { name: 'literature-rescue-deliver', file: './skills/literature-rescue-deliver/SKILL.md' },
]

export const inject = ['skills']

export function apply(ctx, config = {}) {
  const entries =
    Array.isArray(config.skills) && config.skills.length > 0
      ? config.skills
      : DEFAULT_SKILLS

  for (const entry of entries) {
    if (!entry || typeof entry.file !== 'string') continue
    const file = resolve(packageRoot, entry.file)
    let raw
    try {
      raw = readFileSync(file, 'utf8')
    } catch (error) {
      console.warn(`[literature-rescue] cannot read skill ${file}: ${error.message}`)
      continue
    }

    const { meta, body } = parseFrontmatter(raw)
    const name = entry.name ?? meta.name
    const description = entry.description ?? meta.description
    if (!name || !description) {
      console.warn(`[literature-rescue] skill ${file} missing name or description`)
      continue
    }

    const note = entry.note ?? RUNTIME_NOTE
    const skill = {
      name,
      description,
      source: 'runtime',
      content: `${note}${body.replace(/^\s+/, '')}`,
      resourceBase: { kind: 'directory', path: dirname(file) },
    }
    if (meta.whenToUse) skill.whenToUse = meta.whenToUse
    ctx.effect(() => ctx.skills.register(skill))
  }
}

function parseFrontmatter(raw) {
  const match = /^---\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/.exec(raw)
  if (!match) return { meta: {}, body: raw }
  const lines = match[1].split(/\r?\n/)
  const meta = {}
  for (let i = 0; i < lines.length; i += 1) {
    const field = /^([A-Za-z0-9_-]+):[ \t]*(.*)$/.exec(lines[i])
    if (!field) continue
    const key = field[1]
    let value = field[2].trim()
    if (/^[>|][+-]?$/.test(value)) {
      const parts = []
      while (i + 1 < lines.length && /^[ \t]+\S/.test(lines[i + 1])) {
        parts.push(lines[i + 1].trim())
        i += 1
      }
      value = (value.startsWith('|') ? parts.join('\n') : parts.join(' ')).trim()
    } else {
      value = value.replace(/^(['"])(.*)\1$/, '$2')
    }
    meta[key] = value
  }
  return { meta, body: raw.slice(match[0].length) }
}
