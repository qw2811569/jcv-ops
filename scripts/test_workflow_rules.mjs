import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { execFileSync, spawnSync } from 'node:child_process'
import { test } from 'node:test'
import { SOURCE_ROOT, commonRules, hash, renderRules } from './sync-work-order-rules.mjs'
import { audit, PINNED_FILES, renderExisting, verifySources } from './audit-workflow-rules.mjs'

const PINS = {
  'workflow/AGENTS.shared.md': '57d682d6d81a61f452ad162a4f21dc38a4310be11d2408214bd413ee95c2b0c5',
  'workflow/review-policy.md': '150e3bf7e0578cb939d2273559193e406ef4092ddda0993df4b81111f94a9781',
  'scripts/sync-work-order-rules.mjs': 'f050e52b0ae67fd92e5f4499302578dad95e6a9d17f970b3213479cec5bd0a6f'
}
const BEGIN = '<!-- jcv-work-order:begin -->', END = '<!-- jcv-work-order:end -->'
const V1 = '<!-- jcv-work-order:begin v1 -->'
const common = commonRules()
const block = renderRules(`${BEGIN}\n${END}`, common)
const v1 = block.replace(BEGIN, V1).replace(/^<!-- generated from [^\n]* -->\n/m, '')

function fixture(t) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'ops13-rules-'))
  t.after(() => fs.rmSync(root, { recursive: true, force: true }))
  for (const file of [...PINNED_FILES, 'workflow/source-files.tsv']) {
    fs.mkdirSync(path.dirname(path.join(root, file)), { recursive: true })
    fs.copyFileSync(path.join(SOURCE_ROOT, file), path.join(root, file))
  }
  const entries = [block, v1].map((body, index) => {
    const file = path.join(root, `entry-${index}.md`)
    fs.writeFileSync(file, `before ${index}\n\n${body}\n\nafter ${index}\n`)
    return file
  })
  return { root, entries }
}

test('三個來源檔與獨立固定 SHA 相等；trimEnd hash 另算', () => {
  for (const [file, expected] of Object.entries(PINS)) assert.equal(hash(fs.readFileSync(path.join(SOURCE_ROOT, file))), expected)
  assert.equal(verifySources(SOURCE_ROOT).length, 3)
  assert.equal(hash(common), 'e38064ae5fb8e7f46f39242db98775bc213bccabd2e70f2e50aa5b65e66e518e')
  assert.match(fs.readFileSync(path.join(SOURCE_ROOT, 'workflow/review-policy.md'), 'utf8'), /JCV-REVIEW-20261104-v1/)
})

test('兩種現役包裝產生結果相同；不改任何入口 bytes 或 mtime', t => {
  const options = fixture(t)
  const before = options.entries.map(file => [fs.readFileSync(file), fs.statSync(file).mtimeMs])
  const report = audit(options)
  assert.equal(report.pass, true)
  assert.deepEqual(report.entries.map(entry => entry.format), ['generated', 'v1'])
  options.entries.forEach((file, index) => {
    assert.deepEqual(fs.readFileSync(file), before[index][0])
    assert.equal(fs.statSync(file).mtimeMs, before[index][1])
  })
  assert.equal(renderExisting(`outside\n${block}\ntail`, common), `outside\n${block}\ntail`)
  assert.equal(renderExisting(v1, common), v1)
})

test('正文、宣告 hash、額外空白漂移皆拒絕且不寫回', t => {
  const { root, entries } = fixture(t)
  for (const changed of [block.replace('Codex 只讀審查', 'Codex 審查'), block.replace(hash(common), 'a'.repeat(64)), block.replace(END, `\n${END}`)]) {
    assert.notEqual(changed, block)
    fs.writeFileSync(entries[0], changed)
    assert.equal(audit({ root, entries }).pass, false)
    assert.equal(fs.readFileSync(entries[0], 'utf8'), changed)
  }
})

test('缺失、重複、倒置與未知 begin 標記皆拒絕', () => {
  for (const text of ['plain', `${block}\n${block}`, `${END}\n${BEGIN}`, block.replace(BEGIN, '<!-- jcv-work-order:begin v2 -->')]) {
    assert.throws(() => renderExisting(text, common), /malformed_work_order_block/)
  }
})

test('source pin 或 manifest 路徑漂移拒絕', t => {
  const { root, entries } = fixture(t)
  fs.appendFileSync(path.join(root, 'workflow/review-policy.md'), '\nchanged\n')
  assert.equal(audit({ root, entries }).pass, false)
  assert.match(audit({ root, entries }).errors[0].reason, /source_drift/)
  fs.appendFileSync(path.join(root, 'workflow/source-files.tsv'), '../outside\t' + 'a'.repeat(64) + '\t' + 'b'.repeat(40) + '\n')
  assert.throws(() => verifySources(root), /invalid_source_manifest/)
})

test('installation 真實解析來源並驗證 hash；CLI 正負件有明確退出碼', t => {
  const { root, entries } = fixture(t)
  const installation = path.join(root, 'installation.json')
  fs.writeFileSync(installation, JSON.stringify({ sourceRoot: root, ruleSha256: hash(common) }))
  assert.equal(audit({ installation, entries }).pass, true)
  const argv = [path.join(SOURCE_ROOT, 'scripts/audit-workflow-rules.mjs'), '--installation', installation, ...entries]
  const report = JSON.parse(execFileSync(process.execPath, argv, { encoding: 'utf8' }))
  assert.equal(report.pass, true)
  fs.writeFileSync(installation, JSON.stringify({ sourceRoot: root, ruleSha256: 'wrong' }))
  const failed = spawnSync(process.execPath, argv, { encoding: 'utf8' })
  assert.equal(failed.status, 1)
  assert.equal(JSON.parse(failed.stdout).errors[0].reason, 'installation_rule_sha_mismatch')
})
