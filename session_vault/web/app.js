import {icon} from './icons.js'

const $ = selector => document.querySelector(selector)
const $$ = selector => document.querySelectorAll(selector)
const timeOf = at => new Date(at * 1000).toLocaleTimeString('zh-CN', {hour12:false})
const dateOf = at => new Date(at * 1000).toLocaleDateString('zh-CN', {year:'numeric', month:'long', day:'numeric'})
const shortId = row => row.id.slice(0, 8)
const nameOf = row => row.topics.slice(0, 2).join(' · ') || '未分类会话'
const sourceIcon = key => `<i class="client ${key}">${icon(key, 17)}</i>`
const wide = matchMedia('(min-width: 1180px)')
let data, detail, selected, request = 0, detailRequest = 0
let view = 'all', client = '', limit = 30, reverse = false, auto = true, lastQuery = ''
let timer, typing, failed = false, eventLimit = 6
const popup = $('#popup'), drawer = $('#drawer')
$$('[data-icon]').forEach(e => { e.innerHTML = icon(e.dataset.icon) })

async function api(path, body) {
  const response = await fetch('/api/' + path, {
    method:'POST', headers:{'Content-Type':'application/json', 'X-Session-Vault':'1'},
    body:JSON.stringify(body), signal:AbortSignal.timeout(12000)
  })
  if (!response.ok) throw Error()
  return response.json()
}

function schedule(ms) {
  clearTimeout(timer)
  if (!document.hidden && (auto || (!failed && data?.scanning))) timer = setTimeout(() => reload(), ms)
}

async function reload(refresh=false) {
  const seq = ++request
  const q = $('#query').value.trim()
  clearTimeout(timer)
  $('#refresh').classList.add('busy')
  try {
    const result = await api('query', {q, refresh})
    if (seq !== request) return
    if (lastQuery !== q) limit = 30
    if (!data) {
      for (const [key, label] of Object.entries(result.states)) {
        $('#status').add(new Option(label, key))
      }
    }
    lastQuery = q
    data = result
    failed = false
    $('#auto').classList.remove('offline')
    render()
  } catch {
    if (seq !== request) return
    failed = true
    $('#auto').classList.add('offline')
    $('#notice').hidden = false
    $('#notice').textContent = '无法连接本机服务，当前数据可能已过期。请检查服务后刷新。'
    $('#time').textContent = '已断开'
    if (!data) $('#rows').innerHTML = '<div class="empty">本机索引不可用</div>'
  } finally {
    if (seq === request) {
      $('#refresh').classList.toggle('busy', !!data?.scanning && !failed)
      schedule(data?.scanning && !failed ? 800 : 10000)
    }
  }
}

// All interpolated values are enums, generated hex IDs, fixed labels or numbers.
function update(el, html) {
  if (el._html === html) return
  const previous = el.contains(document.activeElement) && document.activeElement.dataset
  el.innerHTML = html
  el._html = html
  if (previous) {
    for (const k of ['id', 'action', 'client']) {
      if (previous[k] != null) el.querySelector(`[data-${k}="${previous[k]}"]`)?.focus({preventScroll:true})
    }
  }
}

function relative(at) {
  const diff = Math.max(data.now - at, 0)
  if (diff < 60) return '刚刚'
  if (diff < 3600) return Math.floor(diff / 60) + ' 分钟前'
  if (diff < 86400) return Math.floor(diff / 3600) + ' 小时前'
  if (diff < 604800) return Math.floor(diff / 86400) + ' 天前'
  const d = new Date(at * 1000)
  return `${d.getMonth()+1} 月 ${d.getDate()} 日`
}

function badge(row) {
  return `<span class="badge ${row.state}"><span class="dot"></span>${data.states[row.state]}</span>`
}

function chart(rows) {
  const bins = Array(24).fill(0)
  for (const r of rows) {
    const age = Math.floor((data.now - r.last) / 3600)
    if (age >= 0 && age < 24) bins[23-age]++
  }
  $('#dayCount').textContent = bins.reduce((a,b) => a+b, 0) + ' 条'
  const max = Math.max(...bins, 1)
  update($('#chart'), bins.map((n,i) => {
    const h = n ? 4 + 34*n/max : 2
    return `<rect x="${i*10}" y="${40-h}" width="6.5" height="${h}" rx="1.4" class="${n ? 'hit' : ''}"><title>距今 ${23-i}–${24-i} 小时 · ${n} 条</title></rect>`
  }).join(''))
}

function render() {
  if (!data) return
  const {report, counts, rows, synced, scanning} = data
  $('#demo').hidden = !data.demo
  $('#time').textContent = failed ? '已断开' : scanning ? '索引更新中…' : synced ? timeOf(synced) + ' 更新' : '等待索引'
  const warnings = []
  if (failed || data.failed) warnings.push('刷新失败，当前数据可能已过期。')
  if (synced && !scanning && !Object.values(report).some(r => r.folders)) warnings.push('未发现可读目录。请打开「数据源」检查支持的格式。')
  if (Object.values(report).some(r => r.skipped)) warnings.push('有记录暂时不可读，请查看「数据源」。')
  $('#notice').hidden = !warnings.length
  $('#notice').textContent = warnings.join(' ')
  $('#connected').textContent = Object.values(report).filter(r => r.folders).length + ' / 3'
  update($('#clients'), Object.entries(data.clients).map(([key, label]) =>
    `<button data-client="${key}" aria-pressed="${client === key}">${sourceIcon(key)}${label}<b>${counts[key] || 0}</b></button>`).join(''))
  const base = rows.filter(r => !client || r.client === client)
  const issues = base.filter(r => r.flags.length)
  $('#attention').textContent = issues.length || ''
  const stats = [base.length, base.filter(r => r.state === 'running').length, issues.length]
  $$('#overview strong').forEach((e, i) => e.textContent = synced ? stats[i] : '—')
  chart(base)
  $$('[data-view]').forEach(b => b.setAttribute('aria-pressed', view === b.dataset.view))
  const title = {all:'会话总览', timeline:'时间线', health:'健康诊断'}[view]
  $('h1').textContent = title
  document.title = 'Session Vault · ' + title
  const status = $('#status').value
  const days = Number($('#period').value)
  const mode = view === 'health' ? 'health' : status === 'running' ? 'running' : days === 1 ? 'day' : ''
  $$('[data-mode]').forEach(b => b.classList.toggle('chosen', b.dataset.mode === mode))
  const filtered = (view === 'health' ? issues : base).filter(r =>
    (!status || status === r.state) && (!days || data.now-r.last < days*86400))
  if (reverse) filtered.reverse()
  const scope = [client && data.clients[client], lastQuery && '关键词匹配', status && data.states[status],
                 days && $('#period').selectedOptions[0].textContent].filter(Boolean)
  $('#scope').hidden = !scope.length
  update($('#scope'), `<span>${scope.join(' · ')}</span><button data-action="clear">清除筛选 ${icon('close',13)}</button>`)
  $('#count').textContent = filtered.length
  const list = filtered.slice(0,limit)
  if (!list.some(r => r.id === selected)) {
    selected = filtered[0]?.id
    eventLimit = 6
    drawer.close()
  }
  let day = '', html = ''
  for (const r of list) {
    const date = dateOf(r.last)
    if (view === 'timeline' && day !== date) {
      html += `<h3 class="date">${date}</h3>`
      day = date
    }
    const subtitle = view === 'health' ? '<code>' + shortId(r) + '</code> · ' + data.signals[r.flags[0]] : data.clients[r.client] + ' <code>· ' + shortId(r) + '</code>'
    html += `<button class="row" data-id="${r.id}" aria-pressed="${r.id === selected && wide.matches}">
      <span class="identity">${sourceIcon(r.client)}<span><b>${nameOf(r)}</b><small>${subtitle}</small></span></span>
      ${badge(r)}<span class="num">${r.turns}</span><span class="num">${r.calls}</span>
      <time title="${date} ${timeOf(r.last)}">${view === 'timeline' ? timeOf(r.last) : relative(r.last)}</time>
    </button>`
  }
  update($('#rows'), html || `<div class="empty">${icon('search',27)}${!synced ? '正在建立本机索引…' : scope.length ? '没有匹配的会话' : view === 'health' ? '未检测到健康提示' : '暂无可显示的会话'}
    ${scope.length ? '<button data-action="clear">清除筛选</button>' : ''}</div>`)
  $('#more').hidden = filtered.length <= limit
  $('#more').textContent = `加载更多 · 还剩 ${filtered.length - list.length} 条`
  if (wide.matches || drawer.open) loadDetail()
}

const closeButton = `<button class="square" data-action="close" aria-label="关闭">${icon('close')}</button>`

async function loadDetail() {
  const seq = ++detailRequest
  const el = wide.matches ? $('#detail') : drawer
  if (!selected) {
    detail = null
    return update(el, '<div class="empty">选择会话查看详情</div>')
  }
  if (detail?.row.id !== selected) {
    el.scrollTop = 0
    eventLimit = 6
    detail = null
    update(el, '<div class="empty">正在读取…</div>')
  }
  try {
    const result = await api('detail', {id:selected})
    if (seq !== detailRequest || selected !== result.row.id) return
    detail = result
    showDetail(el)
  } catch {
    if (seq === detailRequest) update(el, `<div class="empty">详情不可用，请刷新后重试。${el === drawer ? closeButton : ''}</div>`)
  }
}

function showDetail(el) {
  const {row:r, events} = detail
  const usage = r.used ? r.used.toLocaleString('en-US') : '未记录'
  const pct = r.limit && r.used ? Math.floor(100*r.used/r.limit) : null
  const health = r.flags.length ? r.flags.map(k => `<li>${data.signals[k]}</li>`).join('') : '<li>未触发健康提示</li>'
  const timeline = events.slice(-eventLimit).reverse().map(([at, kind]) =>
    `<li class="${kind}"><span>${data.events[kind]}</span><time title="${dateOf(at)}">${at ? (dateOf(at) === dateOf(r.last) ? '' : new Date(at*1000).toLocaleDateString('zh-CN') + ' ') + timeOf(at) : '—'}</time></li>`).join('')
  update(el, `<div class="panelTitle"><h2>会话详情</h2>${el === drawer ? closeButton : badge(r)}</div>
    <div class="about">
      <h3>${nameOf(r)}</h3>
      <div class="byline">${sourceIcon(r.client)}${data.clients[r.client]} <code>${shortId(r)}</code>${el === drawer ? badge(r) : ''}</div>
      <div class="numbers">
        <span>轮次<b>${r.turns}</b></span><span>工具调用<b>${r.calls}</b></span><span>错误记录<b>${r.errors}</b></span>
      </div>
      ${r.pending ? `<p class="muted">有 ${r.pending} 次调用尚未记录返回结果</p>` : ''}
      <div class="usage"><span>上下文估算</span><strong>${pct === null ? usage + (r.used ? ' tokens' : '') : pct + '%'}</strong></div>
      ${pct === null ? '' : `<progress aria-label="上下文占用" value="${Math.min(100,pct)}" max="100"></progress>
      <div class="usage muted">${usage} / ${r.limit.toLocaleString('en-US')} tokens</div>`}
      ${r.client === 'ag' ? '<p class="muted">轮次、调用与状态由步骤类型估算</p>' : ''}
      <div class="health ${r.flags.length ? 'flag' : ''}">${icon(r.flags.length ? 'warn' : 'shield',16)}<ul>${health}</ul></div>
      <button class="primary" data-action="export">${icon('export',17)}导出脱敏摘要</button>
    </div>
    <section class="activity">
      <h3>近期事件</h3>
      <p>${dateOf(r.last)} · 最新在前</p>
      <ol>${timeline || '<li>暂无结构化事件</li>'}</ol>
      ${events.length > eventLimit ? '<button class="link" data-action="events">查看更多事件</button>' : ''}
    </section>`)
}

function dialog(title, body) {
  popup.innerHTML = `<div class="panelTitle"><h2 id="popTitle">${title}</h2>${closeButton}</div>${body}`
  popup.showModal()
}

function sources() {
  if (!data) return
  const descriptions = {
    codex:'Codex 当前与归档 JSONL，含 Orca 通过 Codex 保存的会话。',
    claude:'Claude 项目目录中的主会话 JSONL，不含子代理日志。',
    ag:'本机 SQLite 步骤记录，部分事件和调用数为估算。'
  }
  const body = Object.entries(data.clients).map(([k,v]) => {
    const info = data.report[k]
    const count = data.counts[k] || 0
    const state = data.demo ? '演示' : info.folders ? '已读取' : '未发现'
    return `<section><h3>${sourceIcon(k)}${v}<span>${state} · ${count} 条</span></h3>
      <p>${descriptions[k]}${info.skipped ? ' 暂时无法读取 ' + info.skipped + ' 项。' : ''}</p></section>`
  }).join('')
  dialog('数据源', `<div class="sources">${body}<p>服务每 10 秒检查变更。状态来自本地事件推断，处理期间连续 15 分钟无更新会标记为疑似停滞。最近活动图按末次记录分组。</p>
    <p>关键词仅在本机内存中匹配。标题来自固定主题词表，导出不包含会话原文。关闭本机服务即释放索引。</p></div>`)
}

let exportText = ''
function preview() {
  if (!detail) return
  exportText = detail.markdown
  dialog('脱敏摘要预览', `<pre></pre><div class="actions">
    <button data-action="copy">${icon('copy',16)}复制摘要</button>
    <button class="primary" data-action="save">${icon('export',16)}下载 Markdown</button></div>`)
  $('pre').textContent = exportText
}

function menu(open) {
  $('#sidebar').classList.toggle('open', open)
  $('#shade').hidden = !open
  $('#menu').setAttribute('aria-expanded', open)
  $('main').inert = open
  $('#sidebar').inert = !open && matchMedia('(max-width: 900px)').matches
  if (open) $('[data-view="all"]').focus()
  else if ($('#sidebar').inert && $('#sidebar').contains(document.activeElement)) $('#menu').focus()
}

function clearFilters() {
  client = ''
  $('#query').value = ''
  $('#status').value = ''
  $('#period').value = '0'
  limit = 30
  clearTimeout(typing)
  reload()
}

document.addEventListener('click', async e => {
  const b = e.target.closest('button')
  if (!b) return
  const d = b.dataset
  if (b.id === 'menu') return menu(true)
  if (b.closest('#sidebar') || b.id === 'shade') menu(false)
  if (b.id === 'sources') return sources()
  if (b.id === 'refresh') return reload(true)
  if (b.id === 'auto') {
    auto = !auto
    b.setAttribute('aria-pressed', auto)
    $('#autoLabel').textContent = auto ? '自动刷新' : '已暂停'
    b.querySelector('i').innerHTML = icon(auto ? 'pause' : 'play')
    if (auto) reload()
    else clearTimeout(timer)
    return
  }
  if (b.id === 'sort') {
    reverse = !reverse
    selected = null
    $('#sort span').textContent = reverse ? '↑' : '↓'
  } else if (b.id === 'more') limit += 30
  else if (d.view) {
    view = d.view
    // Explicit filters still apply on the diagnostics and timeline views.
    limit = 30
  } else if (d.client) {
    client = client === d.client ? '' : d.client
    limit = 30
  } else if (d.mode) {
    view = d.mode === 'health' ? 'health' : 'all'
    if (d.mode === 'all') return clearFilters()
    $('#status').value = d.mode === 'running' ? 'running' : ''
    $('#period').value = d.mode === 'day' ? '1' : '0'
    limit = 30
  } else if (d.id) {
    selected = d.id
    if (!wide.matches) drawer.showModal()
  } else if (d.action === 'clear') return clearFilters()
  else if (d.action === 'events') {
    eventLimit += 30
    return showDetail(wide.matches ? $('#detail') : drawer)
  } else if (d.action === 'close') return b.closest('dialog').close()
  else if (d.action === 'export') return preview()
  else if (d.action === 'save') {
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([exportText], {type:'text/markdown;charset=utf-8'}))
    a.download = 'session-facts.md'
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 3000)
    return
  } else if (d.action === 'copy') {
    try {
      await navigator.clipboard.writeText(exportText)
      b.textContent = '已复制'
    } catch {
      b.textContent = '请手动复制'
    }
    return
  } else return
  render()
})

$('#query').addEventListener('input', () => {
  clearTimeout(typing)
  ++request // discard a response issued before this input, including during debounce
  typing = setTimeout(() => reload(), 220)
})
for (const el of $$('.filter select')) el.addEventListener('change', () => {
  limit = 30
  render()
})
document.addEventListener('keydown', e => {
  if (popup.open || drawer.open) return
  if (e.key === 'Escape' && !$('#shade').hidden) {
    menu(false)
    $('#menu').focus()
  } else if (e.key === '/' && !e.ctrlKey && !e.metaKey && e.target !== $('#query')) {
    e.preventDefault()
    $('#query').focus()
  }
})
for (const modal of [drawer, popup]) {
  modal.addEventListener('click', e => {
    if (e.target === modal) {
      const r = modal.getBoundingClientRect()
      if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) modal.close()
    }
  })
}
wide.addEventListener('change', () => {
  drawer.close()
  render()
})
matchMedia('(max-width: 900px)').addEventListener('change', () => menu(false))
document.addEventListener('visibilitychange', () => {
  if (document.hidden) clearTimeout(timer)
  else if (auto || data?.scanning) reload()
})
menu(false)
reload()
