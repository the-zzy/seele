import fs from 'node:fs/promises'
import path from 'node:path'
import jpeg from 'jpeg-js'

const TABS = ['股民之家', '投资锦囊', '学员心声', '观点', '智盈优选']
const HEADER = /(?:^|\n)(智盈圈|和信投研)(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}|\d{2}\.\d{2} \d{2}:\d{2}:\d{2})\n/g

export function parsePosts(documentText, tab) {
  const text = String(documentText || '')
  const matches = [...text.matchAll(HEADER)]
  return matches.map((match, index) => {
    const start = match.index + match[0].length
    const end = index + 1 < matches.length ? matches[index + 1].index : text.length
    let body = text.slice(start, end)
    body = body.split(/\n(?:所示观点策略及分析结果仅供参考|首页\n|点击加载更多)/)[0]
    body = body.replace(/\n[￼]+\s*$/, '').trim()
    const title = body.split('\n').find(line => line.trim() && line !== '￼')?.trim() || ''
    const code = (body.match(/(?:【新增案例】|案例分享：|【案例教学】)[^\n]{0,45}?(\d{6})/) || [])[1] || ''
    return {
      tab,
      author: match[1],
      published_at: match[2],
      title,
      code,
      expanded: !/(?:^|\n)全文(?:\n|$)/.test(body),
      body,
    }
  }).filter(post => post.title)
}

export function mergePosts(oldPosts, newPosts) {
  const byKey = new Map(oldPosts.map(post => [postKey(post), post]))
  for (const post of newPosts) {
    const key = postKey(post)
    const old = byKey.get(key)
    if (!old || (post.expanded && !old.expanded) || post.body.length > old.body.length) byKey.set(key, post)
  }
  return [...byKey.values()]
}

function postKey(post) {
  return `${post.tab}|${post.author}|${post.published_at}|${post.title.slice(0, 80)}`
}

function elementIndex(tree, label) {
  const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = String(tree || '').match(new RegExp(`(?:^|\\n)\\s*(\\d+) 文本 ${escaped}(?:\\n|$)`))
  return match ? Number(match[1]) : null
}

async function snapshot(sky, window) {
  // sky needs screenshot geometry to click indexed mini-program elements.
  const state = await sky.get_window_state({ window, include_screenshot: true, include_text: true })
  return state
}

async function refresh(sky, window, delayMs = 350) {
  if (delayMs) await new Promise(resolve => setTimeout(resolve, delayMs))
  return snapshot(sky, window)
}

async function clickLabel(sky, state, label) {
  let current = state
  for (let attempt = 0; attempt < 2; attempt++) {
    const index = elementIndex(current.accessibility?.tree, label)
    if (index === null) return { clicked: false, state: current }
    try {
      await sky.click({ window: current.window, element_index: index })
      return { clicked: true, state: current }
    } catch (error) {
      if (!/not available in cached app state|coordinate input geometry is unavailable/.test(String(error))) throw error
      current = await snapshot(sky, current.window)
    }
  }
  return { clicked: false, state: current }
}

async function selectTab(sky, state, target) {
  let current = state
  for (let step = 0; step < TABS.length; step++) {
    const visible = TABS.filter(tab => elementIndex(current.accessibility?.tree, tab) !== null)
    if (!visible.length) {
      current = await refresh(sky, current.window, 500)
      continue
    }
    const next = visible.includes(target)
      ? target
      : visible.sort((a, b) => Math.abs(TABS.indexOf(a) - TABS.indexOf(target)) - Math.abs(TABS.indexOf(b) - TABS.indexOf(target)))[0]
    if (!next) break
    const clicked = await clickLabel(sky, current, next)
    if (!clicked.clicked) break
    current = await refresh(sky, current.window, 650)
    current = await refresh(sky, current.window, 450)
    if (next === target) return current
  }
  throw new Error(`Cannot navigate to tab ${target}`)
}

async function expandVisible(sky, state) {
  let current = state
  for (const button of redButtons(state)) {
    const before = (current.accessibility?.document_text.match(/(?:^|\n)收起(?:\n|$)/g) || []).length
    try {
      await sky.click({ window: current.window, screenshotId: current.screenshots[0].id, x: button.x, y: button.y })
    } catch (error) {
      if (!/coordinate input geometry is unavailable|not available in cached app state/.test(String(error))) throw error
      current = await snapshot(sky, current.window)
      continue
    }
    current = await refresh(sky, current.window, 400)
    current = await refresh(sky, current.window, 200)
    const after = (current.accessibility?.document_text.match(/(?:^|\n)收起(?:\n|$)/g) || []).length
    if (after > before) return { expanded: true, state: current }
    if (after < before) {
      // A previously expanded post was clicked. Restore it immediately.
      await sky.click({ window: current.window, screenshotId: current.screenshots[0].id, x: button.x, y: button.y })
      current = await refresh(sky, current.window, 400)
    }
  }
  return { expanded: false, state: current }
}

function redButtons(state) {
  const shot = state.screenshots?.[0]
  if (!shot?.url?.startsWith('data:image/jpeg;base64,')) return []
  const image = jpeg.decode(Buffer.from(shot.url.split(',')[1], 'base64'), { useTArray: true })
  const rows = []
  for (let y = 180; y < image.height - 35; y++) {
    let red = 0
    for (let x = Math.floor(image.width * 0.85); x < image.width - 20; x++) {
      const i = (y * image.width + x) * 4
      const r = image.data[i], g = image.data[i + 1], b = image.data[i + 2]
      if (r > 180 && g < 140 && b < 140 && r > g * 1.5) red++
    }
    if (red >= 2) rows.push(y)
  }
  const clusters = []
  for (const y of rows) {
    const last = clusters.at(-1)
    if (last && y - last.at(-1) <= 2) last.push(y)
    else clusters.push([y])
  }
  return clusters.filter(group => group.length >= 7 && group.length <= 25)
    .map(group => ({ x: image.width - 72, y: Math.round((group[0] + group.at(-1)) / 2) }))
}

function visualFingerprint(state) {
  const shot = state.screenshots?.[0]
  if (!shot?.url?.startsWith('data:image/jpeg;base64,')) return ''
  const image = jpeg.decode(Buffer.from(shot.url.split(',')[1], 'base64'), { useTArray: true })
  let key = ''
  for (let y = 190; y < image.height - 40; y += 24) {
    for (let x = Math.floor(image.width * 0.58); x < image.width - 20; x += 24) {
      if (x > 610 && x < 690 && y > 570 && y < 670) continue // mouse halo
      const i = (y * image.width + x) * 4
      key += String.fromCharCode(33 + (image.data[i] >> 5), 33 + (image.data[i + 1] >> 5), 33 + (image.data[i + 2] >> 5))
    }
  }
  return key
}

async function rewindToTop(sky, state) {
  let current = state
  let still = 0
  for (let i = 0; i < 30 && still < 3; i++) {
    const before = visualFingerprint(current)
    await sky.scroll({ window: current.window, x: Math.round(current.screenshots[0].width * 0.78), y: 400, scrollX: 0, scrollY: -12000 })
    current = await refresh(sky, current.window, 350)
    still = visualFingerprint(current) === before ? still + 1 : 0
  }
  return current
}

async function save(outputFile, result) {
  await fs.mkdir(path.dirname(outputFile), { recursive: true })
  const tempFile = `${outputFile}.tmp`
  await fs.writeFile(tempFile, JSON.stringify(result, null, 2), 'utf8')
  await fs.rename(tempFile, outputFile)
  const columns = ['栏目', '发布时间', '股票代码', '标题', '关注区间', '第一目标', '第二目标', '第三目标', '防守区间', '建议仓位', '全文已展开']
  const rows = result.posts.filter(post => post.code).map(post => {
    const field = (...labels) => {
      for (const label of labels) {
        const match = post.body.match(new RegExp(`(?:【?${label}】?)[：:]\\s*([^\\n]+)`))
        if (match) return match[1].trim()
      }
      return ''
    }
    return [post.tab, post.published_at, post.code, post.title, field('关注区间', '关注价格'), field('第一目标'), field('第二目标'), field('第三目标'), field('防守区间', '防守价格'), field('建议仓位', '仓位建议'), post.expanded ? '是' : '否']
  })
  const quote = value => `"${String(value).replaceAll('"', '""')}"`
  await fs.writeFile(outputFile.replace(/\.json$/i, '') + '.csv', '\ufeff' + [columns, ...rows].map(row => row.map(quote).join(',')).join('\r\n'), 'utf8')
}

/** Operates the already logged-in WeChat mini-program through the supplied sky UI API. */
export async function readHexin({ sky, outputFile, maxActions = 25, tabs = TABS, rewind = true, currentTab = null, onProgress = () => {} }) {
  const apps = await sky.list_apps()
  const candidates = apps.flatMap(app => app.windows || []).filter(window => window.title === '和信投研')
  if (candidates.length !== 1) throw new Error(`Expected one 和信投研 window, found ${candidates.length}`)
  let window = await sky.get_window({ id: candidates[0].id, app: candidates[0].app })
  await sky.activate_window({ window })
  let state = await snapshot(sky, window)
  window = state.window
  let result = { source: '微信小程序：和信投研', updated_at: new Date().toISOString(), complete: false, posts: [], tabs: {} }
  try {
    result = { ...result, ...JSON.parse(await fs.readFile(outputFile, 'utf8')) }
  } catch (error) {
    if (error.code !== 'ENOENT') throw error
  }
  let actions = 0
  for (const tab of tabs) {
    if (actions >= maxActions) break
    if (currentTab !== tab) state = await selectTab(sky, state, tab)
    actions++
    if (rewind) state = await rewindToTop(sky, state)
    window = state.window
    let stagnantScrolls = 0
    let tabActions = 0
    let accessibilityLimitReached = false
    while (actions < maxActions && stagnantScrolls < 4) {
      const text = state.accessibility?.document_text || ''
      result.posts = mergePosts(result.posts, parsePosts(text, tab))
      result.tabs[tab] = { posts: result.posts.filter(post => post.tab === tab).length, completed: false }
      result.updated_at = new Date().toISOString()
      await save(outputFile, result)
      onProgress({ tab, actions, posts: result.posts.length, expanded: result.posts.filter(post => post.tab === tab && post.expanded).length })
      if (text.length >= 20000) {
        accessibilityLimitReached = true
        break
      }

      if (elementIndex(state.accessibility?.tree, '全文') !== null && redButtons(state).length) {
        const fullClick = await expandVisible(sky, state)
        if (fullClick.expanded) {
          actions++
          tabActions++
          state = fullClick.state
          window = state.window
          continue
        }
        state = fullClick.state
        window = state.window
      }

      const beforeImage = visualFingerprint(state)
      const beforeText = text
      await sky.scroll({ window, x: Math.round(state.screenshots[0].width * 0.78), y: 620, scrollX: 0, scrollY: 900 })
      actions++
      tabActions++
      state = await refresh(sky, window, 650)
      window = state.window
      if (visualFingerprint(state) === beforeImage && state.accessibility?.document_text === beforeText) stagnantScrolls++
      else stagnantScrolls = 0
    }
    const remaining = result.posts.filter(post => post.tab === tab && !post.expanded).length
    result.tabs[tab] = { ...result.tabs[tab], completed: !accessibilityLimitReached && stagnantScrolls >= 4 && remaining === 0, actions: tabActions, remaining_unexpanded: remaining, accessibility_limit_reached: accessibilityLimitReached }
    await save(outputFile, result)
    currentTab = tab
  }
  result.complete = tabs.every(tab => result.tabs[tab]?.completed)
  result.updated_at = new Date().toISOString()
  await save(outputFile, result)
  return { outputFile, actions, complete: result.complete, tabs: result.tabs, posts: result.posts.length }
}
