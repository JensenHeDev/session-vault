// The desktop-probe feature runs these interactions only on synthetic demo data.
(() => {
  const q = s => document.querySelector(s)
  const n = s => document.querySelectorAll(s).length
  const click = s => q(s).click()
  const stage = window.probeStage || 0
  const row = '.entry'
  const action = name => '[data-action=' + name + ']'
  const go = () => { window.probeStage = stage + 1 }
  switch (stage) {
    case 0:
      if (q('.handoff') && q('#sync').textContent.includes('已同步')) { click('.chain'); go() }
      break
    case 1:
      if (n('.nested') === 4) { click('#pause'); go() }
      break
    case 2:
      if (q('#sync').textContent.includes('已暂停')) { click('#pause'); click(action('share')); go() }
      break
    case 3:
      if (n('mark') === 5 && !q(row) && !document.body.innerHTML.includes('Atlas')) { click(action('source')); go() }
      break
    case 4:
      if (q('pre mark') && !document.body.innerText.includes('Atlas')) { click(action('save')); go() }
      break
    case 5:
      if (q('dialog[open] [data-action=exports]')) { click(action('close')); click(action('local')); go() }
      break
    case 6:
      if (q('.handoff')) { click(action('visual')); click('[data-id=health]'); go() }
      break
    case 7:
      if (n(row) === 3) { click('.entry .badge.error'); go() }
      break
    case 8:
      if (q(action('ignore'))) { click(action('ignore')); go() }
      break
    case 9:
      if (n(row) === 2) { click('[data-id=ignored]'); go() }
      break
    case 10:
      if (q(action('restore'))) { click(action('restore')); go() }
      break
    case 11:
      if (!q(row)) { click('[data-id=health]'); go() }
      break
    case 12:
      if (n(row) === 3) return 15
  }
  return stage * 256 + (stage ? 7 : 0)
})()
