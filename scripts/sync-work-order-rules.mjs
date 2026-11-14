#!/usr/bin/env node
// @ts-check
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'

export const SOURCE_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const BEGIN = '<!-- jcv-work-order:begin -->', END = '<!-- jcv-work-order:end -->'
export const hash = (s) => createHash('sha256').update(s).digest('hex')
const shellQuote = (s) => `'${s.replaceAll("'", "'\\''")}'`
const json = (p) => JSON.parse(fs.readFileSync(p, 'utf8'))

export function commonRules(root = SOURCE_ROOT) {
  return fs.readFileSync(path.join(root, 'workflow/AGENTS.shared.md'), 'utf8').trimEnd()
}
export function renderRules(previous, common) {
  const block = `${BEGIN}\n<!-- generated from qw2811569/jcv-agent-bridge:workflow/AGENTS.shared.md; sha256=${hash(common)} -->\n${common}\n${END}`
  const n = previous.split(BEGIN).length - 1, m = previous.split(END).length - 1
  if (n !== m || n > 1) throw new Error('malformed_work_order_block')
  if (n) {
    const a = previous.indexOf(BEGIN), b = previous.indexOf(END)
    if (b < a) throw new Error('malformed_work_order_block')
    return previous.slice(0, a) + block + previous.slice(b + END.length)
  }
  return `${previous.trimEnd()}\n\n${block}\n`
}
export function writeAtomic(file, body, mode = 0o644) {
  if (fs.existsSync(file) && fs.lstatSync(file).isSymbolicLink()) throw new Error(`symlink_refused:${file}`)
  fs.mkdirSync(path.dirname(file), { recursive: true })
  const temp = `${file}.wo-${process.pid}`
  try { fs.writeFileSync(temp, body, { mode, flag: 'wx' }); fs.renameSync(temp, file) }
  finally { if (fs.existsSync(temp)) fs.unlinkSync(temp) }
}

export function ruleTargets(root = SOURCE_ROOT) {
  const projects = ['P1', 'P2', 'P3', 'P4'].map(id => json(path.join(root, `workflow/projects/${id}.json`)))
  return [...projects, { id: 'P5', root: path.join(path.dirname(projects[0].root), 'test-research'), rulesOnly: true, sharedGitRoot: projects[0].root }]
}
const commonGitDir = repo => fs.realpathSync(execFileSync('git', ['-C', repo, 'rev-parse', '--path-format=absolute', '--git-common-dir'], { encoding: 'utf8' }).trim())

export function syncRules({ root = SOURCE_ROOT, targets, apply = false, receiptDir, writeConfig = true }) {
  const common = commonRules(root), changes = [], errors = []
  // 先檢查全部目標，缺項一次報；先計畫，再變更，避免缺 repo 時只同步一半。
  for (const target of targets) {
    try {
      const repo = fs.realpathSync(target.root)
      const override = path.join(repo, 'AGENTS.override.md')
      const entry = fs.existsSync(override) && fs.readFileSync(override, 'utf8').trim() ? override : path.join(repo, 'AGENTS.md')
      const before = fs.readFileSync(entry, 'utf8')
      const configFile = path.join(repo, '.jcv/workflow.json')
      if (target.rulesOnly && (target.id !== 'P5' || !target.sharedGitRoot || commonGitDir(repo) !== commonGitDir(target.sharedGitRoot))) throw new Error('rules_only_git_mismatch')
      const config = fs.existsSync(configFile) ? json(configFile) : target.config ?? { ...target }
      if (!target.rulesOnly && (config.id !== target.id || config.repository !== target.repository)) throw new Error('project_identity_mismatch')
      const configBody = `${JSON.stringify(config, null, 2)}\n`
      const claude = path.join(repo, 'CLAUDE.md')
      const ruleFiles = [[entry, renderRules(before, common)]]
      if (fs.existsSync(claude)) ruleFiles.push([claude, renderRules(fs.readFileSync(claude, 'utf8'), common)])
      for (const [file, after] of [...ruleFiles, ...(target.rulesOnly || !writeConfig ? [] : [[configFile, configBody]])]) {
        if (fs.existsSync(file) && fs.lstatSync(file).isSymbolicLink()) throw new Error(`symlink_refused:${file}`)
        const old = fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : null
        changes.push({ projectId: target.id, file, before: old, after, changed: old !== after })
      }
    } catch (e) { errors.push({ projectId: target.id, reason: e.message }) }
  }
  if (errors.length) return { pass: false, errors, applied: false }
  if (apply) {
    if (!receiptDir) throw new Error('receipt_dir_required')
    fs.mkdirSync(receiptDir, { recursive: true, mode: 0o700 })
    const backup = changes.filter((c) => c.changed)
    writeAtomic(path.join(receiptDir, 'restore.json'), `${JSON.stringify(backup.map(({ file, before, after }) => ({ file, before, installedSha256: hash(after) })), null, 2)}\n`, 0o600)
    for (const c of backup) {
      // 不覆寫計畫之後別人剛改的入口。
      const current = fs.existsSync(c.file) ? fs.readFileSync(c.file, 'utf8') : null
      if (current !== c.before) throw new Error(`concurrent_edit:${c.file}`)
      writeAtomic(c.file, c.after, fs.existsSync(c.file) ? fs.statSync(c.file).mode & 0o777 : 0o644)
    }
  }
  return { pass: apply || changes.every((c) => !c.changed), applied: apply, ruleSha256: hash(common), changes: changes.map(({ before, after, ...c }) => ({ ...c, sha256: hash(after) })) }
}

export function installCommand(root = SOURCE_ROOT) {
  const dir = path.join(os.homedir(), '.config/jcv-workflow')
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 })
  writeAtomic(path.join(dir, 'installation.json'), `${JSON.stringify({ sourceRoot: root, ruleSha256: hash(commonRules(root)) }, null, 2)}\n`, 0o600)
  writeAtomic(path.join(dir, 'availability.json'), fs.readFileSync(path.join(root, 'workflow/availability.json'), 'utf8'), 0o600)
  writeAtomic(path.join(os.homedir(), '.local/bin/jcv-work-order'), `#!/bin/sh\nexec node ${shellQuote(path.join(root, 'scripts/work-orders.mjs'))} "$@"\n`, 0o755)
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const args = process.argv.slice(2)
    if (args[0] === '--restore') {
      const entries = json(args[1])
      for (const e of entries) if (!fs.existsSync(e.file) || hash(fs.readFileSync(e.file, 'utf8')) !== e.installedSha256) throw new Error(`restore_concurrent_edit:${e.file}`)
      for (const e of entries) { if (e.before === null) fs.unlinkSync(e.file); else writeAtomic(e.file, e.before) }
      console.log(JSON.stringify({ pass: true, restored: entries.length }))
    } else {
      const targets = ruleTargets()
      const apply = args.includes('--apply')
      const report = syncRules({ targets, apply, receiptDir: path.join(SOURCE_ROOT, '.tmp/work-orders-sync', new Date().toISOString().replaceAll(':', '-')) })
      if (apply && report.pass) installCommand()
      console.log(JSON.stringify(report, null, 2))
      if (!report.pass) process.exitCode = 1
    }
  } catch (e) { console.error(e.message); process.exitCode = 1 }
}
