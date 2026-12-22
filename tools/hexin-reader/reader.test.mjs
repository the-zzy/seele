import assert from 'node:assert/strict'
import test from 'node:test'
import { mergePosts, parsePosts } from './reader.mjs'

test('parses a collapsed recommendation and upgrades it after expanding', () => {
  const short = parsePosts('智盈圈2026-11-05 10:00:00\n【新增案例】000001 测试\n关注区间：1-2\n全文\n', '投资锦囊')
  const full = parsePosts('智盈圈2026-11-05 10:00:00\n【新增案例】000001 测试\n关注区间：1-2\n补充正文\n收起\n', '投资锦囊')
  const merged = mergePosts(short, full)
  assert.equal(merged.length, 1)
  assert.equal(merged[0].code, '000001')
  assert.equal(merged[0].expanded, true)
  assert.match(merged[0].body, /补充正文/)
})

test('keeps identical titles posted at different times', () => {
  const text = '智盈圈2026-11-05 10:00:00\n【新增案例】000001 测试\n全文\n\n智盈圈2026-11-05 11:00:00\n【新增案例】000001 测试\n全文\n'
  const posts = parsePosts(text, '投资锦囊')
  assert.equal(mergePosts(posts, posts).length, 2)
})
