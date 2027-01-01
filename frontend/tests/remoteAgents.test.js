// node --test: 远程 A2A 自定义 Agent 的纯逻辑（票 15，spec 0149 §1/§2/§5）。
// 覆盖 URL 规则、名字/表单校验、POST/PUT payload（令牌空＝不改、空串＝清除）、
// 徽标、probe 原因映射、远程标识与 slotAgentOptions 的远程透传。
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import {
  REMOTE_PROTOCOLS, isRemoteAgent, isRemoteSession, normalizeRemoteUrl, probeReasonKey, probeSummary,
  remoteBadge, remoteCreatePayload, remoteFormOk, remoteFormProblems, remoteProbeOk, remoteNameProblem, remoteUpdatePayload,
  remoteUrlProblem,
} from '../src/remoteAgents.js'
import { slotAgentOptions } from '../src/slotAgent.js'

const here = fileURLToPath(new URL('.', import.meta.url))
const root = here + '../../'

test('remoteAgents: url rules reject credentials, query, fragment and bad characters', () => {
  assert.equal(remoteUrlProblem(''), 'empty')
  assert.equal(remoteUrlProblem('   '), 'empty')
  assert.equal(remoteUrlProblem('ftp://a'), 'scheme')
  assert.equal(remoteUrlProblem('a.example.com'), 'scheme')
  assert.equal(remoteUrlProblem('http://u:p@host/x'), 'credentials')
  assert.equal(remoteUrlProblem('https://host/a?x=1'), 'query')
  assert.equal(remoteUrlProblem('https://host/a#top'), 'fragment')
  assert.equal(remoteUrlProblem('https://hos t/x'), 'chars')
  assert.equal(remoteUrlProblem('https://host/(x)'), 'chars')
  assert.equal(remoteUrlProblem('https://host/\\x'), 'chars')
  assert.equal(remoteUrlProblem('https://host/"x'), 'chars')
  assert.equal(remoteUrlProblem('https://host:port/x'), 'host') // port must be digits
  assert.equal(remoteUrlProblem('https://host:99999/x'), 'host')
})

test('remoteAgents: url rules accept hosts, ports, IPv6 and path prefixes', () => {
  assert.equal(remoteUrlProblem('http://localhost'), '')
  assert.equal(remoteUrlProblem('https://127.0.0.1:8730'), '')
  assert.equal(remoteUrlProblem('https://host.example/a2a-prefix/'), '')
  assert.equal(remoteUrlProblem('http://[::1]:9000/x'), '')
  assert.equal(remoteUrlProblem('https://host:8730/a b'), 'chars')
})

test('remoteAgents: trailing slashes are normalized away', () => {
  assert.equal(normalizeRemoteUrl('https://host.example/a2a/'), 'https://host.example/a2a')
  assert.equal(normalizeRemoteUrl('https://host.example/'), 'https://host.example')
  assert.equal(normalizeRemoteUrl('  https://host.example  '), 'https://host.example')
})

test('remoteAgents: name rules follow letters, digits, - and _', () => {
  assert.equal(remoteNameProblem('a2a_helper-1'), '')
  assert.equal(remoteNameProblem(''), 'name')
  assert.equal(remoteNameProblem('we hook'), 'name')
  assert.equal(remoteNameProblem('中文名'), 'name')
  assert.equal(remoteNameProblem('x'.repeat(65)), 'name')
})

test('remoteAgents: form problems cover every field', () => {
  const p = remoteFormProblems({ name: 'ok', display_name: 'x'.repeat(61), icon: 'x'.repeat(9),
    description: 'd'.repeat(201), url: 'http://u:p@h', protocol: '0.2', token: 't'.repeat(513) })
  assert.equal(p.name, '')
  assert.equal(p.display_name, 'display_name')
  assert.equal(p.icon, 'icon')
  assert.equal(p.description, 'description')
  assert.equal(p.url, 'credentials')
  assert.equal(p.protocol, 'protocol')
  assert.equal(p.token, 'token')
  assert.equal(remoteFormOk({ name: 'ok', url: 'https://h', protocol: '1.0' }, { withName: true }), true)
  assert.equal(remoteFormOk({ name: 'bad name', url: 'https://h', protocol: '1.0' }, { withName: true }), false)
  // 编辑时不校验名字（name 不可改）
  assert.equal(remoteFormOk({ name: '', url: 'https://h', protocol: '0.3.0' }, { withName: false }), true)
})

test('remoteAgents: create payload sends token only when filled', () => {
  const body = remoteCreatePayload({ name: 'a', display_name: 'A', icon: '', description: ' d ',
    url: 'https://h/x/', protocol: '0.3.0', token: '' })
  assert.deepEqual(body, { name: 'a', display_name: 'A', icon: '🤖', description: 'd',
    url: 'https://h/x', protocol: '0.3.0' })
  assert.equal('token' in remoteCreatePayload({ name: 'a', url: 'https://h', protocol: '1.0', token: 'sek' }), true)
  assert.equal(remoteCreatePayload({ name: 'a', url: 'https://h', protocol: '1.0', token: 'sek' }).token, 'sek')
})

test('remoteAgents: update payload keeps the token unless told to clear', () => {
  // 留空＝不改：不带 token 字段
  const keep = remoteUpdatePayload({ display_name: 'A', url: 'https://h', protocol: '1.0', token: '' })
  assert.equal('token' in keep, false)
  assert.deepEqual(keep, { display_name: 'A', icon: '🤖', description: '', url: 'https://h', protocol: '1.0' })
  // 非空＝换成新令牌
  assert.equal(remoteUpdatePayload({ url: 'https://h', protocol: '1.0', token: 'new' }).token, 'new')
  // 勾了「清除令牌」＝空串
  assert.equal(remoteUpdatePayload({ url: 'https://h', protocol: '1.0', token: '' }, { clearToken: true }).token, '')
})

test('remoteAgents: badges and remote flags', () => {
  assert.equal(remoteBadge('0.3.0'), 'A2A 0.3.0')
  assert.equal(remoteBadge('1.0'), 'A2A 1.0')
  assert.equal(remoteBadge(''), 'A2A 1.0') // 缺省按 1.0
  assert.deepEqual(REMOTE_PROTOCOLS, ['0.3.0', '1.0'])
  assert.equal(isRemoteAgent({ source: 'remote', remote: { url: 'u' } }), true)
  assert.equal(isRemoteAgent({ kind: 'remote' }), true)
  assert.equal(isRemoteAgent({ source: 'project' }), false)
  assert.equal(isRemoteAgent(null), false)
  assert.equal(isRemoteSession({ kind: 'remote' }), true)
  assert.equal(isRemoteSession({ remote: { url: 'u' } }), true)
  assert.equal(isRemoteSession({ source: 'system' }), false)
  assert.equal(isRemoteSession(null), false)
})

test('remoteAgents: probe reasons map unknown codes to other', () => {
  for (const r of ['url', 'timeout', 'connect', 'dns', 'tls', 'certificate', 'redirect',
    'status', 'not_card', 'protocol_mismatch', 'unauthorized', 'other']) {
    assert.equal(probeReasonKey(r), r)
  }
  assert.equal(probeReasonKey('whatever'), 'other')
  assert.equal(probeReasonKey(undefined), 'other')
})

test('remoteAgents: probe summary is name · description · vVersion (spec 0149 §5)', () => {
  assert.deepEqual(probeSummary({ name: 'writer', version: '1.0', description: 'does things', skills: [1, 2] }),
    ['writer', 'does things', 'v1.0'])
  assert.deepEqual(probeSummary({ name: 'x', protocol: '0.3.0' }), ['x', 'v0.3.0'])
  assert.deepEqual(probeSummary({}), [])
})

test('remoteAgents: i18n carries the remote agent strings in both languages', () => {
  const src = readFileSync(root + 'frontend/src/i18n.js', 'utf8')
  for (const key of ['agentSrcRemote', 'remoteModelHint', 'remoteNoCompact', 'remoteBadge']) {
    const hits = src.split('\n').filter((l) => l.includes(key + ':')).length
    assert.ok(hits >= 2, `${key} should exist in en and zh (found ${hits})`)
  }
  // 中文界面的入口文案是「添加远程 Agent」
  assert.ok(src.includes("add: '添加远程 Agent'"))
})

test('slotAgentOptions: remote items keep their source and carry the badge fields', () => {
  const items = [
    { name: 'local', display_name: 'Local', source: 'system', ok: true },
    { name: 'proj', source: 'project', ok: true },
    { name: 'far', display_name: 'Far', source: 'remote', remote: { url: 'https://h', protocol: '1.0' }, ok: true },
  ]
  const opts = slotAgentOptions(items, { main: 'Main', project: 'Project', system: 'System', remote: 'Remote A2A' })
  // ADR 0148 补充：下拉按树的先序排（项目一级在前、系统在后、同级按名字、远程最后）
  assert.deepEqual(opts.map((o) => o.source), ['main', 'project', 'system', 'remote'])
  const far = opts[3]
  assert.equal(far.remote, true)
  assert.equal(far.remoteUrl, 'https://h')
  assert.equal(far.sourceLabel, 'Remote A2A')
  assert.equal(opts[1].remote, false)
})

test('remoteProbeOk: testing the connection only needs url + protocol (ux-review R2)', () => {
  assert.equal(remoteProbeOk({ url: 'https://h.example/a2a', protocol: '1.0' }), true)
  assert.equal(remoteProbeOk({ url: 'https://h.example', protocol: '0.3.0', token: 'x' }), true)
  assert.equal(remoteProbeOk({ url: '', protocol: '1.0' }), false)
  assert.equal(remoteProbeOk({ url: 'ftp://h', protocol: '1.0' }), false)
  assert.equal(remoteProbeOk({ url: 'https://h', protocol: '2.0' }), false)
  assert.equal(remoteProbeOk({ url: 'https://h', protocol: '1.0', token: 'x'.repeat(513) }), false)
})
