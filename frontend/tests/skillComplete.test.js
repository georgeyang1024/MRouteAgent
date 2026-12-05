// skillComplete (ADR 0090): the decision logic of the chat editor's "/" skill
// popup — when the list is open, what it filters to, and what confirming a
// skill replaces the draft with. The rules mirror the service's skill-mention
// semantics: a mention only counts at the start of the message, and the name
// field ends at whitespace or a second slash.
import test from 'node:test'
import assert from 'node:assert/strict'
import { skillQuery, filterSkills, completionList, applySkill, keyAction, moveActive } from '../src/skillComplete.js'

const skills = [
  { name: 'code-review', description: 'Review changes', system: false },
  { name: 'Codebase', description: 'Notes about the codebase', system: false },
  { name: 'tdd', description: 'Test first', system: true },
]

test('the list is open only while a mention is being typed at the start', () => {
  assert.equal(skillQuery('/co'), 'co')
  assert.equal(skillQuery('/'), '') // bare slash: the whole list
  assert.equal(skillQuery(' /co'), 'co') // leading whitespace, as the service tolerates
  assert.equal(skillQuery(''), null)
  assert.equal(skillQuery('hello /co'), null) // not at the start: plain text
  assert.equal(skillQuery('x/co'), null)
})

test('the name field ends at whitespace or a second slash', () => {
  assert.equal(skillQuery('/code '), null) // the space closed it
  assert.equal(skillQuery('/code\n'), null)
  assert.equal(skillQuery('/co/de'), null) // a slash is never part of a name
})

test('filtering is a case-insensitive substring of the name, order kept', () => {
  assert.deepEqual(filterSkills(skills, 'CO').map((s) => s.name), ['code-review', 'Codebase'])
  assert.deepEqual(filterSkills(skills, 'review').map((s) => s.name), ['code-review'])
  assert.deepEqual(filterSkills(skills, ''), skills) // bare slash keeps every skill
  assert.equal(filterSkills(skills, 'zzz').length, 0)
  assert.equal(skills.length, 3) // the session list itself is untouched
})

test('completionList is null when closed, otherwise query + items', () => {
  assert.deepEqual(completionList('/t', skills), { query: 't', items: [skills[2]] })
  assert.equal(completionList('/code ', skills), null)
  assert.equal(completionList('a message with /co in it', skills), null)
})

test('confirming replaces the typed part with the full name and a trailing space', () => {
  assert.deepEqual(applySkill('/co', 'code-review'), { text: '/code-review ', caret: 13 })
  assert.deepEqual(applySkill('/', 'tdd'), { text: '/tdd ', caret: 5 })
})

test('confirming keeps the indent and anything after the name field', () => {
  assert.deepEqual(applySkill('  /t', 'tdd'), { text: '  /tdd ', caret: 7 })
  assert.deepEqual(applySkill('/co body text', 'code-review'), { text: '/code-review body text', caret: 13 }) // caret right after the mention, before the kept body
})

test('an open list takes over the four keys and leaves the rest native', () => {
  assert.equal(keyAction('ArrowUp'), 'up')
  assert.equal(keyAction('ArrowDown'), 'down')
  assert.equal(keyAction('Enter'), 'confirm')
  assert.equal(keyAction('Tab'), 'confirm')
  assert.equal(keyAction('Escape'), 'close')
  assert.equal(keyAction('a'), null)
  assert.equal(keyAction('Backspace'), null)
  assert.equal(keyAction('ArrowLeft'), null)
})

test('the highlight wraps around at both ends', () => {
  assert.equal(moveActive(3, 0, 1), 1)
  assert.equal(moveActive(3, 2, 1), 0)
  assert.equal(moveActive(3, 0, -1), 2)
  assert.equal(moveActive(3, 1, -1), 0)
  assert.equal(moveActive(0, 2, 1), 0) // nothing to move in an empty list
})
