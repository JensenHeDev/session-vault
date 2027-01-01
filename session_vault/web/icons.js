const paths = {
  grid:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>',
  heart:'<path d="M2 12h5l3-9 4 18 3-9h5"/>',
  shield:'<path d="m12 2 8 3v6c0 5-3.5 8-8 11-4.5-3-8-6-8-11V5z"/><path d="m8.5 12 2.5 2.5 4.5-5"/>',
  database:'<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 4 16 4 16 0V5M4 12c0 4 16 4 16 0"/>',
  rotate:'<path d="M20 10a8 8 0 1 0-1.4 7M20 4v6h-6"/>',
  search:'<circle cx="10.5" cy="10.5" r="7"/><path d="m16 16 5 5"/>',
  down:'<path d="m6 9 6 6 6-6"/>',
  arrow:'<path d="m9 6 6 6-6 6"/>',
  close:'<path d="m6 6 12 12M18 6 6 18"/>',
  filter:'<path d="M3 6h18M6 12h12M10 18h4"/>',
  layers:'<path d="m2 7 10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"/>',
  warn:'<path d="m10.3 4-8 14a2 2 0 0 0 1.7 3h16a2 2 0 0 0 1.7-3l-8-14a2 2 0 0 0-3.4 0ZM12 9v5m0 3v.2"/>',
  export:'<path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/>',
  copy:'<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V3H3v12h2"/>',
  tick:'<path d="m4 12 5 5L20 6"/>',
  menu:'<path d="M3 6h18M3 12h18M3 18h18"/>',
  codex:'<path d="m8 6-6 6 6 6m8-12 6 6-6 6m-2-15-4 18"/>',
  claude:'<path d="M12 3v18M3 12h18M5.6 5.6l12.8 12.8m0-12.8L5.6 18.4" stroke-width="2.7"/>',
  ag:'<path d="m3 19 7-14a2.2 2.2 0 0 1 4 0l7 14M6 14q6-6 12 0" stroke-width="2.6"/>',
  pause:'<path d="M8 5v14m8-14v14" stroke-width="3"/>',
  play:'<path d="M6 4v16l13-8z"/>',
  info:'<circle cx="12" cy="12" r="9"/><path d="M12 11v5m0-9v.2"/>',
  chart:'<path d="M4 20v-6m5 6V4m5 16V9m5 11v-8"/>',
  trend:'<path d="m3 17 6-6 4 4 8-10m-6 0h6v6"/>',
  back:'<path d="M21 12H3m7-7-7 7 7 7"/>'
}
export function icon(name, size=18) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${paths[name]}</svg>`
}
