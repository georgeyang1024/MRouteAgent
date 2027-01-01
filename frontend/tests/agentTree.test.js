// Agent 层级纯函数（票 08 / ADR 0148 补充 / UI 规范 §8.1–§8.2 / §12.4）：
// 树构建与排序、被同名遮盖与辅助 Agent 的可见性、成环兜底、搜索命中与父级
// 上下文、面包屑、祖先链与共享展开集合、远程一级叶子、@ 补全用的平铺序。
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  agentModelDisplay, ancestorNames, buildAgentTree, expandAncestors, expandedKeys, filterTree,
  findNode, flatAgents, flatTree, highlight, resetExpanded, toggleExpandedKey, visibleRows,
} from '../src/agentTree.js'
import { filterAgents } from '../src/agentComplete.js'

const agent = (name, extra = {}) => ({
  name, display_name: name, icon: '🤖', description: '', source: 'system', ok: true, internal: false, parent: '', ...extra,
})

test('tree: an explicit empty icon (the team option) is kept instead of falling back to 🤖', () => {
  const tree = buildAgentTree([
    { name: '__team__', label: '👥 agent团队', icon: '', source: 'team' },
    agent('plain', { icon: undefined }),
  ])
  assert.equal(tree.roots[0].icon, '')
  assert.equal(tree.roots[1].icon, '🤖')
})

test('tree: project roots first, then system, then remote; same level sorted by name', () => {
  const tree = buildAgentTree([
    agent('sys-b'), agent('remote-b', { source: 'remote', remote: { url: 'https://r/b', protocol: '1.0' } }),
    agent('sys-a'), agent('proj-b', { source: 'project' }), agent('remote-a', { source: 'remote', kind: 'remote' }),
    agent('proj-a', { source: 'project' }),
  ])
  assert.deepEqual(tree.roots.map((n) => n.name), ['proj-a', 'proj-b', 'sys-a', 'sys-b', 'remote-a', 'remote-b'])
  assert.deepEqual(tree.roots.map((n) => n.depth), [0, 0, 0, 0, 0, 0])
  assert.equal(tree.roots[4].hasChildren, false) // 远程是一级叶子
  assert.equal(tree.roots[4].remote, true)
  assert.equal(tree.roots[4].remoteProtocol, '1.0')
  assert.equal(tree.roots[5].remoteUrl, 'https://r/b')
})

test('tree: children hang under their parent sorted by name; preorder puts parent first', () => {
  const tree = buildAgentTree([
    agent('parent-b', { display_name: '父 B' }),
    agent('parent-a', { display_name: '父 A', source: 'project' }),
    agent('child-z', { parent: 'parent-a' }),
    agent('child-a', { parent: 'parent-a' }),
    agent('child-of-b', { parent: 'parent-b' }),
  ])
  assert.deepEqual(tree.roots.map((n) => n.name), ['parent-a', 'parent-b'])
  assert.deepEqual(tree.roots[0].children.map((n) => n.name), ['child-a', 'child-z'])
  assert.equal(tree.roots[1].children[0].name, 'child-of-b')
  assert.deepEqual(flatTree(tree).map((n) => n.name), ['parent-a', 'child-a', 'child-z', 'parent-b', 'child-of-b'])
  assert.deepEqual(findNode(tree, 'child-a').ancestors, ['parent-a'])
  assert.equal(findNode(tree, 'child-a').depth, 1)
  assert.equal(findNode(tree, 'child-a').parent, 'parent-a')
})

test('tree: shadowed system and remote rows are hidden (project wins)', () => {
  const tree = buildAgentTree([
    agent('same', { source: 'project' }),
    agent('same', { source: 'system', shadowed: true }),
    agent('far', { source: 'remote', shadowed: true, remote: { url: 'https://r', protocol: '1.0' } }),
    agent('kept', { source: 'system' }),
  ])
  assert.deepEqual(flatTree(tree).map((n) => n.name), ['same', 'kept'])
  assert.deepEqual(flatAgents([
    agent('x', { source: 'system' }), agent('x', { source: 'system', shadowed: true }),
  ]).map((n) => n.name), ['x'])
  // 同名遮盖时按生效的那个算：挂在被遮盖系统行下的辅助 Agent 挂到生效的项目项下
  const shadowParent = buildAgentTree([
    agent('boss', { source: 'project', display_name: '项目老板' }),
    agent('boss', { source: 'system', shadowed: true, display_name: '系统老板' }),
    agent('helper', { internal: true, parent: 'boss' }),
  ])
  assert.deepEqual(flatTree(shadowParent).map((n) => n.name), ['boss', 'helper'])
  assert.equal(findNode(shadowParent, 'helper').crumb, '项目老板')
})

test('internal: only shown under a valid, visible, non-shadowed parent; carries the aux flag', () => {
  const tree = buildAgentTree([
    agent('boss', { display_name: '老板' }),
    agent('helper', { internal: true, parent: 'boss', display_name: '帮手' }),
    agent('orphan', { internal: true, parent: '' }),
    agent('lost', { internal: true, parent: 'missing' }),
    agent('helper2', { internal: true, parent: 'helper' }), // 辅助挂在辅助下也可以
    agent('boss', { source: 'project', shadowed: false }),
    agent('shadow-boss', { source: 'system', shadowed: true }),
    agent('shadow-child', { internal: true, parent: 'shadow-boss' }),
    agent('self', { internal: true, parent: 'self' }),
  ])
  const names = flatTree(tree).map((n) => n.name)
  assert.deepEqual(names, ['boss', 'helper', 'helper2'])
  const helper = findNode(tree, 'helper')
  assert.equal(helper.internal, true)
  assert.equal(helper.parent, 'boss')
  assert.deepEqual(helper.ancestors, ['boss'])
  assert.equal(findNode(tree, 'helper2').depth, 2)
  assert.deepEqual(findNode(tree, 'helper2').ancestors, ['boss', 'helper'])
  assert.equal(findNode(tree, 'orphan'), null)
  assert.equal(findNode(tree, 'lost'), null)
  assert.equal(findNode(tree, 'shadow-child'), null)
  assert.equal(findNode(tree, 'self'), null)
})

test('tree: invalid/self/cycle parents fall back to root; nodes hanging off a cycle stay in place', () => {
  const tree = buildAgentTree([
    agent('a', { parent: 'b' }),
    agent('b', { parent: 'a' }),
    agent('c', { parent: 'a' }),       // 挂在环上：留在 a 下
    agent('self', { parent: 'self' }), // 自指：回一级
    agent('ok', { parent: 'missing' }), // 父级不存在：回一级
    agent('loop-i', { internal: true, parent: 'loop-j' }),
    agent('loop-j', { internal: true, parent: 'loop-i' }),
    agent('loop-child', { parent: 'loop-i' }),
  ])
  assert.deepEqual(tree.roots.map((n) => n.name), ['a', 'b', 'loop-child', 'ok', 'self'])
  assert.deepEqual(findNode(tree, 'a').children.map((n) => n.name), ['c'])
  assert.equal(findNode(tree, 'a').parent, '')
  assert.equal(findNode(tree, 'b').parent, '')
  assert.equal(findNode(tree, 'c').parent, 'a')
  assert.equal(findNode(tree, 'self').parent, '')
  assert.equal(findNode(tree, 'ok').parent, '')
  // 辅助项在环上没有有效上级 → 隐藏；挂在环上的普通项因父级隐藏而回一级
  assert.equal(findNode(tree, 'loop-i'), null)
  assert.equal(findNode(tree, 'loop-j'), null)
  assert.equal(findNode(tree, 'loop-child').parent, '')
  assert.equal(tree.roots.some((n) => n.name === 'loop-child'), true)
})

test('tree: pinned items (main / team) keep their given order at the top and are never hidden', () => {
  const tree = buildAgentTree([
    { name: '__team__', label: '👥 agent团队', source: 'team' },
    { name: 'main', label: '通用 Agent', icon: '🤖', source: 'main' },
    agent('a', { source: 'project' }),
    agent('shadow', { shadowed: true }),
  ])
  assert.deepEqual(tree.roots.map((n) => n.name), ['__team__', 'main', 'a'])
  assert.equal(tree.roots[0].pinned, true)
  assert.equal(tree.roots[0].depth, 0)
  assert.equal(findNode(tree, 'main').crumb, '')
})

test('visible rows: default collapsed, only expanded nodes show children', () => {
  const tree = buildAgentTree([
    agent('p'), agent('c', { parent: 'p' }), agent('d'),
  ])
  assert.deepEqual(visibleRows(tree, new Set()).map((r) => r.name), ['d', 'p'])
  assert.deepEqual(visibleRows(tree, new Set(['p'])).map((r) => r.name), ['d', 'p', 'c'])
  const rows = visibleRows(tree, new Set(['p']))
  assert.equal(rows[1].expanded, true)
  assert.equal(rows[2].depth, 1)
  assert.equal(rows[0].expanded, false)
})

test('search: case-insensitive substring on name, display_name and description; highlights the match', () => {
  const items = [
    agent('report-bot', { display_name: '报表助手', description: '生成周报' }),
    agent('review', { display_name: 'Reviewer', description: '只读审阅代码', parent: 'report-bot' }),
    agent('other', { description: 'unrelated' }),
  ]
  const tree = buildAgentTree(items)
  assert.deepEqual(filterTree(tree, 'REPORT').map((r) => r.name), ['report-bot'])
  assert.deepEqual(filterTree(tree, '周报').map((r) => r.name), ['report-bot'])
  assert.deepEqual(filterTree(tree, '审阅').map((r) => r.name), ['report-bot', 'review'])
  assert.deepEqual(filterTree(tree, 'nope'), [])
  assert.deepEqual(filterTree(tree, ''), [])
  // display_name 命中
  const reviewer = filterTree(tree, 'review').find((r) => r.name === 'review')
  assert.deepEqual(reviewer.hit.label, [
    { text: 'Review', hit: true }, { text: 'er', hit: false },
  ])
  // 命中片段来自 name/description 也算命中
  assert.deepEqual(filterTree(tree, 'code'), [])
  assert.deepEqual(filterTree(tree, '只读').map((r) => r.name), ['report-bot', 'review'])
  assert.deepEqual(highlight('Report bot', 'report'), [
    { text: 'Report', hit: true }, { text: ' bot', hit: false },
  ])
})

test('search: a hit child pulls its ancestors in as context rows; filtering ignores collapse', () => {
  const items = [
    agent('grand', { display_name: '祖' }),
    agent('parent', { display_name: '父', parent: 'grand' }),
    agent('child', { display_name: '子', parent: 'parent', description: '目标' }),
    agent('sibling', { display_name: '旁', parent: 'parent' }),
    agent('other', { display_name: '无关' }),
  ]
  const tree = buildAgentTree(items)
  const rows = filterTree(tree, '目标')
  assert.deepEqual(rows.map((r) => r.name), ['grand', 'parent', 'child'])
  assert.deepEqual(rows.map((r) => r.matched), [false, false, true])
  assert.deepEqual(rows.map((r) => r.context), [true, true, false])
  assert.equal(rows[0].expanded, true) // 路径全展开
  assert.equal(rows[1].expanded, true)
  assert.equal(rows[2].expanded, false)
  // 命中下级带多级面包屑「祖 › 父」
  assert.equal(rows[2].crumb, '祖 › 父')
  assert.equal(rows[0].crumb, '')
  // 命中上级时不带出未命中的下级
  assert.deepEqual(filterTree(tree, '父').map((r) => r.name), ['grand', 'parent'])
})

test('ancestors, breadcrumbs and the shared expanded set', () => {
  const tree = buildAgentTree([
    agent('grand', { display_name: '祖' }),
    agent('parent', { display_name: '父', parent: 'grand' }),
    agent('child', { display_name: '子', parent: 'parent' }),
    agent('root'),
  ])
  assert.deepEqual(ancestorNames(tree, 'child'), ['grand', 'parent'])
  assert.deepEqual(ancestorNames(tree, 'root'), [])
  assert.deepEqual(ancestorNames(tree, 'missing'), [])
  assert.equal(findNode(tree, 'child').crumb, '祖 › 父')
  const set = new Set()
  assert.equal(expandAncestors(tree, 'child', set), true)
  assert.deepEqual([...set], ['grand', 'parent'])
  assert.equal(expandAncestors(tree, 'child', set), false)
  // 模块级共享展开集合：可切换、可重置
  resetExpanded()
  toggleExpandedKey('parent')
  assert.equal(expandedKeys.has('parent'), true)
  toggleExpandedKey('parent')
  assert.equal(expandedKeys.has('parent'), false)
  expandedKeys.add('grand')
  resetExpanded()
  assert.equal(expandedKeys.size, 0)
})

test('flatAgents: preorder flat list feeds @ completion with crumb, aux and remote data', () => {
  const list = flatAgents([
    agent('parent', { display_name: '父', source: 'project' }),
    agent('helper', { display_name: '帮手', internal: true, parent: 'parent' }),
    agent('remote-a', { display_name: '远端', source: 'remote', remote: { url: 'https://r/a', protocol: '0.3.0' } }),
    agent('hidden', { internal: true, parent: '' }),
    agent('gone', { source: 'system', shadowed: true }),
  ])
  assert.deepEqual(list.map((n) => n.name), ['parent', 'helper', 'remote-a'])
  const helper = list[1]
  assert.equal(helper.internal, true)
  assert.equal(helper.crumb, '父')
  const remote = list[2]
  assert.equal(remote.remote, true)
  assert.equal(remote.remoteUrl, 'https://r/a')
  assert.equal(remote.remoteProtocol, '0.3.0')
  assert.equal(remote.crumb, '')
  // @ 补全仍然按 name/显示名过滤，平铺命中；辅助与远程都在
  const options = [{ name: 'main', label: '通用 Agent', source: 'main' }, ...list]
  assert.deepEqual(filterAgents(options, '帮').map((a) => a.name), ['helper'])
  assert.deepEqual(filterAgents(options, '远端').map((a) => a.name), ['remote-a'])
})

test('agent model display: pin shows the model name, auto shows the order, none follows system', () => {
  const labels = { followSystem: '跟随系统默认', random: '随机', auto: (order) => `排序:${order}` }
  assert.equal(agentModelDisplay({ pin: 'deepseek/deepseek-chat' }, labels), 'deepseek/deepseek-chat')
  assert.equal(agentModelDisplay({ auto: 'high' }, labels), '排序:high')
  assert.equal(agentModelDisplay({ auto: 'random' }, labels), '随机')
  assert.equal(agentModelDisplay(null, labels), '跟随系统默认')
  assert.equal(agentModelDisplay(undefined, labels), '跟随系统默认')
  assert.equal(agentModelDisplay('x/y', labels), 'x/y')
})
