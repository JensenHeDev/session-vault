import {icon} from './icons.js'

export const esc = value => String(value??'').replace(/[&<>"']/g,c=>
  ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))
const pad = n => String(n).padStart(2,'0')
export function date(at) {
  const d=new Date(at*1000)
  return at?[d.getFullYear(),pad(d.getMonth()+1),pad(d.getDate())].join('-'):'未知日期'
}
export function time(at) {
  const d=new Date(at*1000)
  return at?pad(d.getHours())+':'+pad(d.getMinutes()):'—'
}
export function badge(row,db) {
  const name=row.ignored?'已忽略':db.states[row.state]
  return `<span class="badge ${row.ignored?'ignored':row.state}">${name}</span>`
}
export function button(action,label,symbol,style='',id='') {
  return `<button class="${style}" data-action="${action}" ${id?'data-id="'+id+'"':''}
    title="${esc(label)}" aria-label="${esc(label)}">${symbol?icon(symbol,16):''}<span>${esc(label)}</span></button>`
}
export function volume(r,short=false) {
  if (!r.used) return '未记录'
  if (!r.limit) return r.used.toLocaleString()+(short?' t':' tokens · 容量未知')
  return Math.floor(r.used/r.limit*100)+'%'
}

function health(r,db) {
  const risk=r.limit?r.used>=r.limit*.8:r.used>=150000
  const gauge=r.limit&&r.used?`<progress value="${r.used}" max="${Math.max(r.used,r.limit)}"
    aria-label="上下文使用比例"></progress>`:''
  const reviewing=['error','stalled'].includes(r.state)
  return `<div class="metrics">
      <div><label>请求轮次</label><strong>${r.turns}</strong></div>
      <div><label>工具调用</label><strong>${r.calls}</strong></div>
      <div class="${r.compactions?'amber':''}"><label>压缩记录</label><strong>${r.compactions} <small>次</small></strong></div>
      <div class="meter ${risk?'amber':''}"><label>上下文水位</label>
        <strong>${volume(r)} ${r.limit&&r.used?`<small>${r.used.toLocaleString()} / ${r.limit.toLocaleString()}</small>`:''}</strong>
        ${gauge}</div>
    </div>
    ${r.flags.length?`<div class="flags ${r.attention?'notice':''}">${icon('info',16)}
      <div>${r.flags.map(f=>db.signals[f]).join('<br>')}</div>
      ${reviewing&&r.incident?button(r.ignored?'restore':'ignore',r.ignored?'恢复提醒':'已核对，忽略',r.ignored?'undo':'tick'):''}</div>`:''}`
}

function chainHTML(links,active) {
  if (links.length<2) return ''
  return `<details class="block" data-fold="chain">
    <summary>${icon('link')}<b>接力脉络</b><span>第 ${active.position} / ${links.length} 棒</span>${icon('down',16)}</summary>
    ${links.map(r=>`<button class="leg ${active.id===r.id?'here':''}" data-action="select" data-id="${r.id}">
      <span class="step">${r.position}</span><span><b>${esc(r.title)}</b>
      <small>${date(r.start)} ${time(r.start)} · ${r.turns} 轮 · 上下文 ${volume(r,true)} · ${r.basis||'起点'}</small>
      ${esc(r.excerpt)}</span></button>`).join('')}
    </details>`
}

const symbols={user:'person',reply:'chat',failed:'warn',error:'warn',question:'info',compact:'layers',round:'clock'}
function timeline(d) {
  const rows=[]
  for (const [at,kind,text] of d.timeline) {
    if (['tool','file','command','outcome'].includes(kind)) {
      let tail=rows.at(-1)
      if (tail?.kind!=='batch') {
        tail={at,kind:'batch',items:[],calls:0,files:0,commands:0}
        rows.push(tail)
      }
      tail.items.push([at,kind,text])
      tail.calls+=kind==='tool'
      tail.files+=kind==='file'
      tail.commands+=kind==='command'
    } else rows.push({at,kind,text})
  }
  // Count ties in source order. Prepending the latest activity on screen
  // must not renumber existing records, even for events in the same second.
  const counts=new Map()
  return rows.map(({at,kind,text,items,calls,files,commands})=>{
    const group=kind+'-'+at
    const index=counts.get(group)||0
    counts.set(group,index+1)
    const key=group+'-'+index
    const body=kind==='batch'?`<details data-fold="${key}">
      <summary>执行记录 · ${[calls&&calls+' 次调用',commands&&commands+' 条命令',files&&files+' 处改动'].filter(Boolean).join(' · ')}
        ${icon('down',15)}</summary>
      ${items.map(([ts,k,t])=>`<div class="log ${k}"><time>${time(ts)}</time><span>${d.labels[k]}</span><code>${esc(t)}</code></div>`).join('')}
      </details>`:`<div class="line"><b>${kind==='round'?'轮次概况':d.labels[kind]}</b><time>${date(at)} · ${time(at)}</time></div>
      ${text.length>330?`<details data-fold="text-${key}"><summary><span class="snippet">${esc(text.slice(0,170))}…</span>
      <small>展开内容 ${icon('down',14)}</small></summary><p>${esc(text)}</p></details>`:`<p>${esc(text)}</p>`}`
    return `<article class="${kind}" data-key="${key}"><i>${icon(symbols[kind]||'terminal',15)}</i><div>${body}</div></article>`
  }).reverse().join('') || '<p>没有可展示的对话或执行记录。</p>'
}

function localContent(d) {
  return chainHTML(d.chain,d.row)+
    (d.files.length?`<details class="block" data-fold="files">
      <summary>${icon('file')}<b>改动文件</b><span>${d.files.length} 个 · 按工具结果推断</span>${icon('down',16)}</summary>
      <pre>${esc(d.files.join('\n'))}</pre></details>`:'')+
    `<div class="handoff" data-key="handoff"><details data-fold="handoff"><summary>${icon('layers')}<b>下一窗交接</b>${icon('down',16)}</summary>
      <p>${esc(d.handoff)}</p></details>${button('handoff','复制交接','copy','primary')}</div>`
}

function highlighted(text) {
  return esc(text).replace(/〔已隐藏：[^〕]*〕/g,m=>'<mark>'+m+'</mark>')
}

export function report(d,db,state) {
  const r=d.row, share=state.share
  const crumb=share?'对外分享 · 脱敏预览':esc(r.project)
  const title=share?esc(d.topics):esc(r.title)
  const dateRange=date(r.start)+' '+time(r.start)+' — '+(date(r.start)!==date(r.last)?date(r.last)+' ':'')+time(r.last)
  const body=state.source?`<pre class="source">${share?highlighted(d.markdown):esc(d.markdown)}</pre>`:
    `<div class="line overline"><i class="${r.client}">${icon(r.client,17)}</i>${db.clients[r.client]}
      ${badge(r,db)}${share?'':`<small>${r.named?'客户端标题':r.title&&d.timeline.some(e=>e[1]==='user')?'首条请求':'主题摘要'} · #${r.id.slice(0,6)}</small>`}</div>
    <h2>${title}</h2>
    <div class="line dateline">${icon('clock',14)} ${dateRange} · 本地时间</div>
    ${share?`<div class="masks"><b>${icon('shield',17)} 已脱敏</b>
      ${d.masks.map(label=>'<mark>'+label+'</mark>').join('')}
      <p>仍包含本地时间、主题标签与统计量，请在分享前核对。</p></div>`:''}
    ${health(r,db)}
    ${share?'':localContent(d)}
    <div class="line section" data-key="section"><h3>${share?'最近轮次':'对话与执行'}</h3><small>最近在前 · ${r.errors} 条错误记录</small></div>
    ${r.client==='ag'?'<p>Antigravity 的状态、轮次和调用量由步骤类型估算。</p>':''}
    ${d.clipped?'<p>长会话仅展示近期节选，较长的内容已截取。</p>':''}
    <div class="timeline" data-key="timeline">${timeline(d)}</div>`
  return `<div class="report-top line">
      ${button('back','返回列表','back','icon-only mobile')}
      <div class="crumb line" title="${esc(d.cwd||'')}">${icon(share?'shield':'folder',16)}
      <b class="ellipsis">${crumb}</b>${!share&&r.folder?button('folder','打开项目目录','open','icon-only'):''}</div>
      <div class="switch">${button('local','本机复盘','eye',share?'':'chosen')}${button('share','对外分享','shield',share?'chosen':'')}</div></div>
    <div class="tools line"><div class="switch">${button('visual','战报','',state.source?'':'chosen')}
      ${button('source','Markdown','',state.source?'chosen':'')}</div>
      ${button('copy','复制全文','copy')}${button('save','导出 MD','export')}</div>
    <div id="story"><div class="paper">${body}</div></div>`
}
