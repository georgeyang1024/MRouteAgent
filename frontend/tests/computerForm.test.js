// node --test: pure helpers of the computer settings form (spec 0130 ticket 08).
import { test } from 'node:test'
import assert from 'node:assert/strict'

import {
  ALL_BACKENDS, backendLabel, backendUnavailableReason, createPayload, isUnchangedToken, outputUrl,
  statusClass, testPayload, testResultClass, updatePayload, validateComputerForm,
} from '../src/computerForm.js'

const base = { id: 'office-pc', name: '办公室', backend: 'mrouteagent', url: 'http://192.168.1.2:8765', token: 'nat_x', workdir: '/data/work', enabled: true }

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

test('outputUrl encodes the task id and each path segment', () => {
  assert.equal(outputUrl('rcpt_1', 'sub/a b.txt'), '/api/tasks/rcpt_1/computer-outputs/sub/a%20b.txt')
})
