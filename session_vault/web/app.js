import {icon} from './icons.js'
import {esc, date, time, badge, volume, report, button} from './report.js'

const $ = id => document.getElementById(id)
const state = {view:'all', client:'', project:'', asc:false, paused:false, source:false,
  selected:'', share:false, folded:new Set(), expanded:new Set()}
const names = {all:'会话总览', timeline:'时间线', health:'需关注', ignored:'已忽略'}
const icons = {all:'grid',timeline:'clock',health:'heart',ignored:'undo'}
let db, detail, timer, searchTimer, listVersion=0, detailVersion=0, cacheKey='', toastTimer
let privateQuery='', pinned=false
const protectedPreview=history.state?.share===true && !location.hash
const key = location.hash.slice(1) || sessionStorage.getItem('session-vault') || ''
if (key) {
  sessionStorage.setItem('session-vault',key)
  history.replaceState({share:protectedPreview},'','/')
}
document.querySelectorAll('[data-icon]').forEach(el => el.innerHTML=icon(el.dataset.icon))

async function api(action, body={}) {
  const response = await fetch('/api/'+action, {method:'POST', cache:'no-store',
    headers:{'Content-Type':'application/json','X-Session-Vault':'1','X-Vault-Access':key},
    body:JSON.stringify(body)})
  if (!response.ok) throw new Error(response.status)
  return response.json()
}

function notify(text) {
  clearTimeout(toastTimer)
  $('toast').textContent=text
  $('toast').hidden=false
  toastTimer=setTimeout(()=>$('toast').hidden=true,3500)
}

function sync() {
  if (!db) return
  const status = db.failed ? '扫描失败' : state.paused ? '已暂停' :
    db.progress ? `正在扫描 ${db.progress.done}/${db.progress.total} 个文件` :
    db.scanning || !db.synced ? '正在扫描' : '已同步 '+time(db.synced)
  setText($('sync'),(db.demo?'合成演示 · ':'')+status)
  const label = state.paused?'恢复自动刷新':'暂停自动刷新'
  if ($('pause').title===label) return
  $('pause').title=label
  $('pause').setAttribute('aria-label',label)
  $('pause').innerHTML=icon(state.paused?'play':'pause')
}

function schedule() {
  clearTimeout(timer)
  if (state.paused || state.share) return
  const startup=db && !db.synced && !db.failed
  const delay=startup ? (db.progress?450:150) : (db?.scanning?1200:10000)
  timer=setTimeout(()=>load(),delay)
}

async function load(refresh=false) {
  if (state.share) return
  const version=++listVersion, q=$('q').value.trim()
  clearTimeout(timer)
  try {
    const data=await api('query',{q,refresh,mode:'local'})
    if (version!==listVersion || state.share || q!==$('q').value.trim()) return
    if ($('status').options.length===1) $('status').insertAdjacentHTML('beforeend',Object.entries(data.states)
      .map(([id,label])=>`<option value="${id}">${label}</option>`).join(''))
    // Follow the newest result while the initial set grows, until the
    // user chooses a session or starts interacting with its report.
    const followNewest=db?.progress && !pinned
    db=data
    sync()
    render(followNewest)
  } catch(err) {
    if (version!==listVersion) return
    $('sync').textContent='连接失败'
    if (!db) {
      update($('list'),'<div class="empty">无法连接本机服务，请重新启动应用。</div>')
      $('report').innerHTML='<div class="empty">'+button('reload','重新加载','rotate')+'</div>'
    }
    else notify('同步失败，仍显示上次快照')
  } finally {
    if (version===listVersion) schedule()
  }
}

function setText(el,text) {
  if (el.textContent!==text) el.textContent=text
}

// Keys are scoped to one parent. Reuse unchanged rows, controls and text
// nodes so focus, selections and measured heights survive a background scan.
function nodeKey(node) {
  if (node.nodeType!==Node.ELEMENT_NODE) return ''
  const {key,fold,action,id}=node.dataset
  return key || fold || node.id || (action ? action+':'+(id||'') : '')
}

function patchChildren(parent,source) {
  const keyed=new Map()
  for (const el of parent.children) {
    const key=nodeKey(el)
    if (key) keyed.set(key,el)
  }
  const wanted=new Set([...source.children].map(nodeKey).filter(Boolean))
  let cursor=parent.firstChild
  for (const fresh of [...source.childNodes]) {
    const key=nodeKey(fresh)
    const old=key?keyed.get(key):cursor
    if (!old || old.nodeName!==fresh.nodeName || nodeKey(old)!==key) {
      parent.insertBefore(fresh,cursor)
      continue
    }
    // Remove vanished siblings (e.g. a resolved warning) in place. Moving
    // the whole timeline around them would detach the focused summary.
    while (cursor && cursor!==old && !wanted.has(nodeKey(cursor))) {
      const next=cursor.nextSibling
      cursor.remove()
      cursor=next
    }
    if (old!==cursor) {
      if (parent.moveBefore) parent.moveBefore(old,cursor)
      else {
        const focus=old.contains(document.activeElement)?document.activeElement:null
        parent.insertBefore(old,cursor)
        focus?.focus({preventScroll:true})
      }
    }
    cursor=old.nextSibling
    if (old.isEqualNode(fresh)) continue
    if (old.nodeType===Node.TEXT_NODE) {
      old.data=fresh.data
      continue
    }
    // An open disclosure is user state, absent from generated markup.
    if (old.localName==='details' && old.open) fresh.open=true
    for (const name of old.getAttributeNames()) {
      if (!fresh.hasAttribute(name)) old.removeAttribute(name)
    }
    for (const {name,value} of fresh.attributes) {
      if (old.getAttribute(name)!==value) old.setAttribute(name,value)
    }
    patchChildren(old,fresh)
  }
  while (cursor) {
    const next=cursor.nextSibling
    cursor.remove()
    cursor=next
  }
}

function patchHTML(el,html) {
  const template=document.createElement('template')
  template.innerHTML=html
  patchChildren(el,template.content)
}

function update(el,html) {
  if (el._last===html) return
  if (!html || !el._last) el.innerHTML=html
  else patchHTML(el,html)
  el._last=html
}

function group(items, field) {
  const buckets=new Map()
  for (const item of items) {
    const k=field(item)
    if (!buckets.has(k)) buckets.set(k,[])
    buckets.get(k).push(item)
  }
  return buckets
}

function nav(action,id,label,count,symbol,active) {
  return `<button data-action="${action}" data-id="${id}" class="${active?'active':''}" aria-pressed="${active}" title="${esc(label)}">
    <i class="${symbol}">${icon(symbol,17)}</i><span class="ellipsis">${esc(label)}</span><small>${count}</small></button>`
}

function rowHTML(row,chain=false,open=false,nested=false,size=0) {
  const title=chain?row.mainTitle:row.title
  const selected=row.id===state.selected
  const when=date(row.last)===date(db.now)?time(row.last):date(row.last).slice(5)+' '+time(row.last)
  return `<div data-key="${nested?'leg':'row'}-${row.id}" class="entry ${selected?'selected':''} ${nested?'nested':''}">
    <button data-action="select" data-id="${row.id}" class="record" aria-pressed="${selected}">
      <span class="line meta"><i class="${row.client}">${icon(row.client,15)}</i>
        ${nested?'第 '+row.position+' 棒':db.clients[row.client]} ${badge(row,db)}
        <time title="${date(row.last)} ${time(row.last)}">${when}</time></span>
      <strong title="${esc(title)}">${esc(title)}</strong>
      ${!nested && row.excerpt?`<span class="ellipsis excerpt">${esc(row.excerpt)}</span>`:''}
      <span class="line stats">${chain?'<span class="spacer"></span>':''}
        ${row.turns} 轮 <b>·</b> ${row.calls} 次调用
        ${row.used?' <b>·</b> '+volume(row,true):''}
        ${row.compactions?'<i title="有压缩记录" class="amber">压缩</i>':''}</span>
    </button>
    ${chain?`<button class="chain" data-action="chain" data-id="${row.chain}" aria-expanded="${open}">
      ${icon('link',14)}${size} 棒${icon(open?'down':'arrow',13)}</button>`:''}
  </div>`
}

function projectHTML(id,rows) {
  const folded=state.folded.has(id)
  let html=`<button class="group" data-action="fold" data-id="${id}" aria-expanded="${!folded}">
    ${icon(folded?'arrow':'down',14)}${icon('folder',15)}<span class="ellipsis">${esc(rows[0].project)}</span>
    <small>${rows.length}</small></button>`
  if (folded) return html
  for (const [chain,items] of group(rows,r=>r.chain)) {
    if (items.length===1) {html+=rowHTML(items[0]); continue}
    const ordered=[...items].sort((a,b)=>a.position-b.position)
    const open=state.expanded.has(chain)
    html+=rowHTML(ordered.at(-1),true,open,false,items.length)
    if (open) html+=ordered.map(r=>rowHTML(r,false,false,true)).join('')
  }
  return html
}

function render(followNewest=false) {
  if (!db || state.share) return
  const clientRows=db.rows.filter(r=>!state.client||r.client===state.client)
  const projects=group(clientRows,r=>r.projectId)
  const scoped=clientRows.filter(r=>!state.project||r.projectId===state.project)
  const lists={all:scoped,timeline:scoped,health:scoped.filter(r=>r.attention),ignored:scoped.filter(r=>r.ignored)}
  update($('views'),Object.keys(lists).map(k=>nav('view',k,names[k],lists[k].length,icons[k],k===state.view)).join(''))
  update($('clients'),Object.entries(db.clients).map(([id,label])=>
    nav('client',id,label,db.rows.filter(r=>r.client===id).length,id,state.client===id)).join(''))
  update($('projects'),nav('project','','全部项目',clientRows.length,'layers',!state.project)+
    Array.from(projects,([id,rows])=>nav('project',id,rows[0].project,rows.length,'folder',state.project===id)).join(''))
  const days=+$('range').value, status=$('status').value
  const rows=lists[state.view].filter(r=>(!status||r.state===status)&&(!days||r.last>=db.now-days*86400))
  if (state.asc) rows.reverse()
  setText($('view'),names[state.view])
  const building=!db.synced && !db.failed
  const suffix=building ? (state.paused?' · 部分结果':' · 索引中') : ''
  setText($('total'),rows.length+' 条'+suffix)
  if ((followNewest && state.selected!==rows[0]?.id) || !rows.some(r=>r.id===state.selected)) {
    pinned=false
    state.selected=rows[0]?.id || ''
    state.source=false
    cacheKey=''
  }
  const html=state.view==='timeline'
    ?Array.from(group(rows,r=>date(r.last)),([day,items])=>`<div class="group" data-key="day-${day}">${day}</div>`+items.map(r=>rowHTML(r)).join('')).join('')
    :Array.from(group(rows,r=>r.projectId),([id,items])=>projectHTML(id,items)).join('')
  let empty=state.view==='health'?'当前范围内暂无提醒':'当前范围内没有会话'
  if (db.failed) empty='扫描失败，请检查数据源'
  else if (building && state.paused) empty='已暂停刷新，恢复后查看剩余结果'
  else if (building) empty=db.progress?'已读取的会话中暂无匹配，正在扫描其余文件…':'正在建立只读索引…'
  update($('list'),html||`<div class="empty">${empty}</div>`)
  if (!state.selected) {
    detail=null; ++detailVersion
    const placeholder=$('report').querySelector(':scope > .empty')
    if (placeholder?.textContent!==empty) $('report').innerHTML='<div class="empty">'+empty+'</div>'
    document.body.classList.remove('reading')
    return
  }
  const current=rows.find(r=>r.id===state.selected)
  // The row includes the chain revision as well as clock-dependent health
  // and review state. A scan timestamp alone does not invalidate a report.
  const next=JSON.stringify(current)
  if (cacheKey!==next) {
    cacheKey=next
    loadDetail(current)
  }
}

async function loadDetail(current) {
  const version=++detailVersion
  const id=state.selected, mode=state.share?'share':'local'
  // Never retain private content across a mode/selection change or when
  // the scanner has rejected the current snapshot.
  const keep=current && !state.share && detail?.row.id===id && !current.flags.includes('stale')
  if (!keep) {
    detail=null
    $('report').innerHTML='<div class="empty">正在读取战报…</div>'
  }
  let data
  try {
    data=await api('detail',{id,mode})
    if (version!==detailVersion || id!==state.selected) return
    detail=data
    paint(keep)
    ++detailVersion // invalidate copy/save callbacks started during the fetch
    if (state.share) $('report').querySelector('[data-action=local]')?.focus({preventScroll:true})
  } catch (err) {
    if (version!==detailVersion || id!==state.selected) return
    cacheKey=''
    if (!data && keep && (err instanceof TypeError || Number(err.message)>=500)) {
      notify('战报更新失败，仍显示上次快照')
      return
    }
    detail=null
    $('report').innerHTML='<div class="empty">会话已变化或不可用。'+
      button(state.share?'local':'retry',state.share?'返回本机':'重新加载','rotate')+'</div>'
  }
}

function paint(keep=false) {
  const root=$('report'), story=$('story')
  const html=report(detail,db,state)
  if (!keep || !story) {
    root.innerHTML=html
    return
  }
  // Capture at commit time: the reader may have scrolled or opened a
  // disclosure while waiting. The newest events are inserted at the top.
  const top=story.getBoundingClientRect().top
  const anchor=story.scrollTop>0 && [...story.querySelectorAll('.paper > :not(.timeline), article')]
    .find(el=>el.getBoundingClientRect().bottom>top)
  const before=anchor && anchor.getBoundingClientRect().top
  patchHTML(root,html)
  if (anchor?.isConnected) story.scrollTop+=anchor.getBoundingClientRect().top-before
}

function changeMode(share) {
  if (share===state.share) return
  history.replaceState({share},'','/')
  state.share=share
  state.source=false
  menu(false)
  document.body.classList.toggle('share',share)
  ++listVersion
  ++detailVersion
  cacheKey=''
  detail=null
  clearTimeout(timer)
  clearTimeout(searchTimer)
  $('toast').hidden=true
  $('toast').textContent=''
  $('popup').close()
  $('popBody').replaceChildren()
  $('report').replaceChildren()
  if (share) {
    privateQuery=$('q').value
    $('q').value=''
    for (const id of ['views','projects','clients','list']) update($(id),'')
    $('total').textContent=''
    $('sync').textContent=''
    db={clients:db.clients,signals:db.signals,states:db.states}
    loadDetail()
  } else {
    db=null
    $('q').value=privateQuery
    privateQuery=''
    $('report').innerHTML='<div class="empty">正在读取本机会话…</div>'
    load()
  }
}

function popup(title,content) {
  $('popBody').innerHTML=`<div class="line"><h2 id="popTitle">${esc(title)}</h2>
    ${button('close','关闭','close','icon-only')}</div>`+content
  if (!$('popup').open) $('popup').showModal()
}

function sources() {
  if (!db || state.share) return
  const hours=Array(24).fill(0)
  for (const row of db.rows) {
    const h=Math.floor((db.now-row.last)/3600)
    if (h>=0 && h<24) hours[23-h]++
  }
  popup('只读数据源',Object.entries(db.clients).map(([id,label])=>{
    const src=db.report[id]
    return `<p class="line"><i class="${id}">${icon(id)}</i><b>${label}</b>
      ${src.folders+' 个目录 · '+(db.counts[id]||0)+' 条 · 跳过 '+src.skipped}</p>`
  }).join('')+`<h3>近 24 小时 · 当前搜索结果的末次活动</h3>
    <div class="hours">${hours.map((n,i)=>`<progress value="${n}" max="${Math.max(...hours,1)}" title="${23-i} 小时前 · ${n} 条"></progress>`).join('')}</div>
    <p>${db.demo?'合成演示，未打开客户端存储。':'每 10 秒检查变化。搜索索引仅存于内存，暂停刷新只冻结界面。'}</p>
    <p>本机复盘含真实信息。对外分享仅保留统计和固定标签。忽略记录与手动保存的战报只写到 Session Vault 的应用目录。</p>
    ${db.stateUnavailable?'<p>本机忽略状态无法读取。</p>':''}`)
}

function menu(show) {
  document.body.classList.toggle('navigation',show)
  $('menu').setAttribute('aria-expanded',show)
}

function reset() {
  Object.assign(state,{project:'',client:'',view:'all',asc:false})
  state.folded.clear()
  $('status').value=''; $('range').value='0'; $('q').value=''
  $('sort').title='最近活动优先'
  $('list').scrollTop=0
  load()
}

async function action(name,id) {
  if (state.share && !['local','share','close','copy','save','exports','source','visual'].includes(name)) return
  switch (name) {
    case 'close': return $('popup').close()
    case 'view': state.view=id; $('status').value=''; break
    case 'client': state.client=state.client===id?'':id; state.project=''; break
    case 'project': state.project=id; state.folded.delete(id); break
    case 'fold': case 'chain': {
      const set=name==='fold'?state.folded:state.expanded
      set.has(id)?set.delete(id):set.add(id)
      return render()
    }
    case 'select': {
      pinned=true
      if (!db.rows.some(r=>r.id===id) || !$('list').querySelector('[data-action="select"][data-id="'+id+'"]')) {
        const target=detail?.chain.find(r=>r.id===id)
        if (target) {
          state.expanded.add(target.chain)
          state.folded.delete(target.projectId)
          if (!db.rows.some(r=>r.id===id)||state.view==='health'||state.view==='ignored'||$('range').value!=='0'||$('status').value) {
            state.selected=id
            state.source=false
            reset()
            return
          }
        }
      }
      const wasSource=state.source
      state.selected=id; state.source=false
      document.body.classList.add('reading')
      render()
      if (wasSource && detail?.row.id===id) paint()
      return
    }
    case 'back': return document.body.classList.remove('reading')
    case 'local': case 'share': return changeMode(name==='share')
    case 'retry': return loadDetail()
    case 'reload': return load()
    case 'visual': case 'source':
      if (state.source===(name==='source')) return
      state.source=name==='source'
      return paint()
    case 'folder': await api('folder',{id:state.selected}); return
    case 'ignore': case 'restore':
      await api('review',{id:state.selected,incident:detail.row.incident,ignore:name==='ignore'})
      notify(name==='ignore'?'已忽略本次异常，可在“已忽略”中恢复':'已恢复提醒')
      return load()
    case 'copy': case 'handoff': {
      const version=detailVersion
      const text=name==='handoff'?detail.handoff:detail.markdown
      try {
        await navigator.clipboard.writeText(text)
        if (version!==detailVersion) return
        notify(name==='handoff'?'已复制下一窗交接摘要':state.share?'已复制脱敏战报':'已复制本机战报，含私密信息')
      } catch {
        if (version!==detailVersion) return
        popup('手动复制','<textarea readonly aria-label="复制内容">'+esc(text)+'</textarea>')
        $('popup').querySelector('textarea').select()
      }
      return
    }
    case 'save': {
      const version=detailVersion
      const bytes=new TextEncoder().encode(detail.markdown)
      const hash=await crypto.subtle.digest('SHA-256',bytes)
      if (version!==detailVersion) return
      const preview=Array.from(new Uint8Array(hash),n=>n.toString(16).padStart(2,'0')).join('')
      const saved=await api('save',{id:state.selected,mode:state.share?'share':'local',last:detail.row.last,preview})
      if (version!==detailVersion) return
      popup('已保存 Markdown','<p>'+esc(saved.name)+'</p>'+button('exports','打开导出目录','folder','primary'))
      return
    }
    case 'exports': return api('exports')
    default: return
  }
  menu(false)
  $('list').scrollTop=0
  render()
}

for (const event of ['pointerdown','focusin','wheel']) {
  $('report').addEventListener(event,()=>{pinned=true},{passive:true})
}
document.addEventListener('click',e=>{
  const el=e.target.closest('[data-action]')
  if (el) action(el.dataset.action,el.dataset.id).catch(err=>notify(err.message==='409'
    ?'会话有更新，请刷新后重试':el.dataset.action==='folder'?'项目不存在、已移动或不是可打开的本地目录':'操作未完成，请检查应用目录或连接'))
})
$('popup').addEventListener('close',()=>{
  if (!$('popup').open) $('popBody').replaceChildren()
})
$('q').oninput=()=>{
  clearTimeout(searchTimer)
  $('list').scrollTop=0
  searchTimer=setTimeout(()=>load(),180)
}
$('pause').onclick=()=>{
  state.paused=!state.paused
  if (state.paused) {++listVersion;clearTimeout(timer);render()} else load()
  sync()
}
$('refresh').onclick=()=>{load(true);if(state.paused) setTimeout(()=>load(),1600)}
$('sort').onclick=()=>{
  state.asc=!state.asc
  $('sort').title=state.asc?'最早活动优先':'最近活动优先'
  $('list').scrollTop=0
  render()
}
$('reset').onclick=reset
$('status').onchange=$('range').onchange=()=>{$('list').scrollTop=0;render()}
$('sources').onclick=sources
$('menu').onclick=()=>menu(!document.body.classList.contains('navigation'))
document.addEventListener('keydown',e=>{
  if ($('popup').open) return
  if (e.key==='Escape') {
    if (state.share) changeMode(false)
    else if (document.body.classList.contains('navigation')) menu(false)
    else document.body.classList.remove('reading')
  }
  if (e.key==='/'&&!state.share&&document.activeElement!==$('q')&&!e.ctrlKey&&!e.metaKey) {
    e.preventDefault(); $('q').focus()
  }
})
// Refreshing during screen sharing must never restore a private dashboard.
if (protectedPreview) {
  state.share=true
  document.body.classList.add('share')
  $('q').value=''
  $('report').innerHTML='<div class="empty">分享预览已清空。'+button('local','返回本机','eye')+'</div>'
  $('report').querySelector('button').focus()
} else load()
