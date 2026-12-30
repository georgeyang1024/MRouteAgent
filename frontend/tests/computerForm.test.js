// node --test: pure helpers of the computer settings form (spec 0130 ticket 08).
import { test } from 'node:test'
import assert from 'node:assert/strict'

import { readFileSync } from 'node:fs'

import {
  ALL_BACKENDS, REMOTE_BASE_BACKEND, backendLabel, backendUnavailableReason, createPayload, defaultRemoteBackend,
  isUnchangedToken, modelsPayload, outputUrl, probePayload, remoteBackends, selfBackendAllowed, statusClass,
  testPayload, testResultClass, updatePayload, validateComputerForm,
} from '../src/computerForm.js'

const base = { id: 'office-pc', name: '办公室', backend: 'mrouteagent', target: 'remote', url: 'http://192.168.1.2:8765', token: 'nat_x', workdir: '/data/work', model: '', enabled: true }

test('validateComputerForm accepts a valid new form and returns an i18n key otherwise', () => {
  assert.equal(validateComputerForm(base, false), '')
  assert.equal(validateComputerForm({ ...base, id: 'local' }, false), 'computers.errors.id')
  assert.equal(validateComputerForm({ ...base, id: 'Bad' }, false), 'computers.errors.id')
  assert.equal(validateComputerForm({ ...base, name: '' }, false), 'computers.errors.name')
  assert.equal(validateComputerForm({ ...base, url: 'ftp://x' }, false), 'computers.errors.url')
  assert.equal(validateComputerForm({ ...base, url: 'http://x/path' }, false), 'computers.errors.url')
  assert.equal(validateComputerForm({ ...base, workdir: 'relative' }, false), 'computers.errors.workdir')
  assert.equal(validateComputerForm({ ...base, workdir: '/' }, false), 'computers.errors.workdir')
  assert.equal(validateComputerForm({ ...base, workdir: 'C:\\' }, false), 'computers.errors.workdir')
  assert.equal(validateComputerForm({ ...base, token: '' }, false), 'computers.errors.token')
  for (const backend of ALL_BACKENDS) {
    assert.equal(validateComputerForm({ ...base, backend }, false), '')
  }
  assert.equal(validateComputerForm({ ...base, backend: 'unknown' }, false), 'computers.errors.backend')
  // editing: id stays, token may be left blank
  assert.equal(validateComputerForm({ ...base, token: '' }, true), '')
})

test('createPayload / updatePayload / testPayload handle the write-only token', () => {
  assert.deepEqual(createPayload(base), { ...base })
  const upd = updatePayload({ ...base, token: '' })
  assert.equal('token' in upd, false)
  assert.equal(updatePayload({ ...base, token: '••••' }).token, undefined)
  assert.equal(updatePayload({ ...base, token: 'nat_new' }).token, 'nat_new')
  assert.equal(isUnchangedToken('  '), true)
  assert.equal(isUnchangedToken('nat_abc'), false)
  const tp = testPayload({ ...base, token: '' })
  assert.equal(tp.id, 'office-pc')
  assert.equal('token' in tp, false)
  assert.equal(testPayload({ ...base, token: 'nat_new' }).token, 'nat_new')
})

test('model is carried by create/update payloads and modelsPayload asks the node', () => {
  assert.equal(createPayload({ ...base, model: 'opencode-go/glm-5.3-flash' }).model, 'opencode-go/glm-5.3-flash')
  assert.equal(updatePayload({ ...base, model: 'opencode-go/hy4-flash' }).model, 'opencode-go/hy4-flash')
  assert.equal(updatePayload({ ...base, model: '' }).model, '')
  const mp = modelsPayload({ ...base, editing: true, originalId: 'office-pc', backend: 'pi', token: '' })
  assert.deepEqual(mp, { backend: 'pi', target: 'remote', url: 'http://192.168.1.2:8765', id: 'office-pc' })
  const fresh = modelsPayload({ ...base, id: 'new-pc', originalId: undefined, backend: 'dsh', token: 'nat_new' })
  assert.deepEqual(fresh, { backend: 'dsh', target: 'remote', url: 'http://192.168.1.2:8765', token: 'nat_new' })
  assert.equal('id' in fresh, false)
})

test('self target needs no url/token and only allows CLI backends', () => {
  const selfForm = { ...base, id: 'local-pi', name: '本机 Pi', backend: 'pi', target: 'self', url: '', token: '' }
  assert.equal(validateComputerForm(selfForm, false), '')
  assert.equal(validateComputerForm({ ...selfForm, backend: 'mrouteagent' }, false), 'computers.errors.selfBackend')
  assert.equal(selfBackendAllowed('pi'), true)
  assert.equal(selfBackendAllowed('mrouteagent'), false)
  const created = createPayload({ ...selfForm, model: 'opencode-go/glm-5.3-flash' })
  assert.equal(created.target, 'self')
  assert.equal('url' in created, false)
  assert.equal('token' in created, false)
  assert.equal(created.model, 'opencode-go/glm-5.3-flash')
  const updated = updatePayload(selfForm)
  assert.equal(updated.target, 'self')
  assert.equal('url' in updated, false)
  assert.equal('token' in updated, false)
  const tested = testPayload(selfForm)
  assert.equal(tested.target, 'self')
  assert.equal('url' in tested, false)
  assert.equal('token' in tested, false)
  assert.equal(tested.workdir, '/data/work')
  const models = modelsPayload({ ...selfForm, originalId: 'local-pi' })
  assert.deepEqual(models, { backend: 'pi', target: 'self', id: 'local-pi' })
})

test('status and test-result classes follow the design mapping', () => {
  assert.equal(statusClass('online'), 'online')
  assert.equal(statusClass('offline'), 'offline')
  assert.equal(statusClass('unauthorized'), 'warn')
  assert.equal(statusClass('disabled'), 'disabled')
  assert.equal(statusClass('unknown'), '')
  assert.equal(testResultClass('ok'), 'ok')
  assert.equal(testResultClass('unreachable'), 'bad')
  assert.equal(testResultClass('workdir'), 'warn')
  assert.deepEqual(ALL_BACKENDS, ['mrouteagent', 'dsh', 'pi', 'opencode', 'claude', 'codex'])
  assert.equal(backendLabel('codex', { codex: 'Codex' }), 'Codex')
  assert.equal(backendUnavailableReason('claude', ['mrouteagent']), 'notInstalled')
  assert.equal(backendUnavailableReason('dsh', ['mrouteagent']), 'notDetected')
  assert.equal(backendUnavailableReason('pi', ['mrouteagent', 'pi']), '')
})

test('probePayload is hello-only: url + token (+ saved id), never workdir or backend', () => {
  const probe = probePayload({ ...base, editing: true, originalId: 'office-pc', token: '' })
  assert.deepEqual(probe, { target: 'remote', url: 'http://192.168.1.2:8765', id: 'office-pc' })
  const fresh = probePayload({ ...base, token: 'nat_new' })
  assert.deepEqual(fresh, { target: 'remote', url: 'http://192.168.1.2:8765', token: 'nat_new' })
  assert.equal('id' in fresh, false)
  const self = probePayload({ ...base, target: 'self', url: '', token: '', originalId: 'local-pi' })
  assert.deepEqual(self, { target: 'self', id: 'local-pi' })
})

test('outputUrl encodes the task id and each path segment', () => {
  assert.equal(outputUrl('rcpt_1', 'sub/a b.txt'), '/api/tasks/rcpt_1/computer-outputs/sub/a%20b.txt')
})

test('remote backend options keep mrouteagent selectable before the probe (ticket 16)', () => {
  // Before any probe/test/saved result: only the base protocol backend is offered.
  assert.deepEqual(remoteBackends(null, null, null), ['mrouteagent'])
  assert.deepEqual(remoteBackends([], [], []), ['mrouteagent'])
  assert.equal(REMOTE_BASE_BACKEND, 'mrouteagent')
  assert.equal(defaultRemoteBackend(), 'mrouteagent')
  // Once known, the remote's own declaration wins (probe → test → saved record).
  assert.deepEqual(remoteBackends(['mrouteagent', 'dsh'], ['mrouteagent', 'pi'], ['mrouteagent']), ['mrouteagent', 'dsh'])
  assert.deepEqual(remoteBackends(null, ['mrouteagent', 'pi'], ['mrouteagent']), ['mrouteagent', 'pi'])
  assert.deepEqual(remoteBackends(null, null, ['mrouteagent', 'opencode']), ['mrouteagent', 'opencode'])
  assert.deepEqual(remoteBackends([' mrouteagent ', 'mrouteagent', ''], null, null), ['mrouteagent'])
  // The dialog actually uses the helpers (source guard against regressing to the old [] fallback).
  const src = readFileSync(new URL('../src/views/ComputersSettings.vue', import.meta.url), 'utf8')
  assert.match(src, /remoteBackends\(probeBackends\.value, remoteTestBackends\.value, remoteSavedBackends\.value\)/)
  assert.match(src, /f\.backend = defaultRemoteBackend\(\)/)
})
