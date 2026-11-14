#!/usr/bin/env node
// 唯讀驗收；不呼叫原產生器的 syncRules 或 installCommand。
import fs from 'node:fs'
import path from 'node:path'
import os from 'node:os'
import { createHash } from 'node:crypto'
import { fileURLToPath } from 'node:url'
import { SOURCE_ROOT, commonRules, hash, renderRules } from './sync-work-order-rules.mjs'

const BEGIN = '<!-- jcv-work-order:begin -->'
const V1 = '<!-- jcv-work-order:begin v1 -->'
const END = '<!-- jcv-work-order:end -->'
export const PINNED_FILES = ['workflow/AGENTS.shared.md', 'workflow/review-policy.md', 'scripts/sync-work-order-rules.mjs']

export function verifySources(root) {
  const lines = fs.readFileSync(path.join(root, 'workflow/source-files.tsv'), 'utf8')
    .split('\n').filter(line => line && !line.startsWith('#'))
  const rows = lines.map(line => line.split('\t'))
  if (rows.length !== PINNED_FILES.length || new Set(rows.map(row => row[0])).size !== rows.length ||
      rows.some(([file, sha, blob, extra]) => !PINNED_FILES.includes(file) || !/^[a-f0-9]{64}$/.test(sha) || !/^[a-f0-9]{40}$/.test(blob) || extra !== undefined)) {
    throw new Error('invalid_source_manifest')
  }
  return rows.map(([file, sha256, gitBlob]) => {
    const bytes = fs.readFileSync(path.join(root, file))
    const blob = createHash('sha1').update(`blob ${bytes.length}\0`).update(bytes).digest('hex')
    if (hash(bytes) !== sha256 || blob !== gitBlob) throw new Error(`source_drift:${file}`)
    return { file, sha256, gitBlob }
  })
}

export function defaultEntries() {
  return ['test', 'jcv-podcast', 'jcv-courses'].flatMap(repo =>
    ['AGENTS.md', 'CLAUDE.md'].map(file => path.join(os.homedir(), 'app', repo, file)))
}

export function renderExisting(previous, common) {
  const begins = [...previous.matchAll(/<!-- jcv-work-order:begin[^\n]*?-->/g)]
  const ends = previous.split(END).length - 1
  if (begins.length !== 1 || ends !== 1 || ![BEGIN, V1].includes(begins[0][0])) throw new Error('malformed_work_order_block')
  const start = begins[0].index, end = previous.indexOf(END)
  if (end < start) throw new Error('malformed_work_order_block')
  const canonical = renderRules(`${BEGIN}\n${END}`, common)
  // P3 已驗收的包裝不含 generated 註解；只轉換包裝，正文不改寫。
  const block = begins[0][0] === V1
    ? canonical.replace(BEGIN, V1).replace(/^<!-- generated from [^\n]* -->\n/m, '')
    : canonical
  return previous.slice(0, start) + block + previous.slice(end + END.length)
}

export function audit({ root = SOURCE_ROOT, entries = defaultEntries(), installation } = {}) {
  const report = { pass: false, root, entries: [], errors: [] }
  try {
    let config
    if (installation) {
      config = JSON.parse(fs.readFileSync(installation, 'utf8'))
      if (typeof config.sourceRoot !== 'string' || !path.isAbsolute(config.sourceRoot)) throw new Error('invalid_installation_source_root')
      root = config.sourceRoot
      report.root = root
    }
    report.sources = verifySources(root)
    const common = commonRules(root)
    report.ruleSha256 = hash(common)
    if (config && config.ruleSha256 !== report.ruleSha256) throw new Error('installation_rule_sha_mismatch')
    for (const file of entries) {
      try {
        const bytes = fs.readFileSync(file), before = bytes.toString('utf8')
        const after = renderExisting(before, common)
        const pass = bytes.equals(Buffer.from(after))
        report.entries.push({ file, pass, format: before.includes(V1) ? 'v1' : 'generated', fileSha256: hash(bytes), expectedFileSha256: hash(after), ruleSha256: report.ruleSha256 })
        if (!pass) report.errors.push({ file, reason: 'generated_block_mismatch' })
      } catch (error) { report.errors.push({ file, reason: error.message }) }
    }
    if (!entries.length) throw new Error('entries_required')
    report.pass = report.errors.length === 0
  } catch (error) { report.errors.push({ reason: error.message }) }
  return report
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    const args = process.argv.slice(2), options = {}, entries = []
    for (let i = 0; i < args.length; i++) {
      if (['--root', '--installation'].includes(args[i])) {
        if (!args[i + 1] || args[i + 1].startsWith('--')) throw new Error('option_value_required')
        options[args[i].slice(2)] = args[++i]
      } else if (args[i].startsWith('--')) throw new Error(`unknown_option:${args[i]}`)
      else entries.push(args[i])
    }
    if (options.root && options.installation) throw new Error('root_and_installation_are_exclusive')
    if (entries.length) options.entries = entries
    const report = audit(options)
    console.log(JSON.stringify(report, null, 2))
    if (!report.pass) process.exitCode = 1
  } catch (error) { console.error(error.message); process.exitCode = 1 }
}
