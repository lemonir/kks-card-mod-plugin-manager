/**
 * 统一 1.5px 线性 SVG 图标库（全站零 Emoji）。
 * 锐利几何风格：stroke-linecap="square" stroke-linejoin="miter"
 */

const ICONS = {
  import: `<path d="M12 3v12"/><path d="M7 10l5 5 5-5"/><path d="M4 17v3h16v-3"/>`,
  gallery: `<rect x="3" y="4" width="18" height="16"/><circle cx="8.5" cy="9.5" r="1.5"/><path d="M21 16l-5-5-4 4-3-3-6 5"/>`,
  organize: `<path d="M3 6h7l2 2h9v11H3z"/><path d="M8 13h8"/><path d="M12 9v8"/>`,
  missing: `<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/><path d="M11 8v3"/><path d="M11 14h.01"/>`,
  convert: `<path d="M4 8h13l-3-3"/><path d="M20 16H7l3 3"/>`,
  settings: `<circle cx="12" cy="12" r="3"/><path d="M12 2v3M12 19v3M4.9 4.9l2.1 2.1M17 17l2.1 2.1M2 12h3M19 12h3M4.9 19.1L7 17M17 7l2.1-2.1"/>`,
  sun: `<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>`,
  moon: `<path d="M20 14.5A8 8 0 0 1 9.5 4a8 8 0 1 0 10.5 10.5z"/>`,
  refresh: `<path d="M20 4v6h-6"/><path d="M4 20v-6h6"/><path d="M6.5 9A7 7 0 0 1 19 8l1 2"/><path d="M17.5 15A7 7 0 0 1 5 16l-1-2"/>`,
  search: `<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/>`,
  folder: `<path d="M3 6h6l2 2h10v11H3z"/>`,
  archive: `<rect x="3" y="4" width="18" height="4"/><path d="M5 8v12h14V8"/><path d="M10 12h4"/>`,
  file: `<path d="M6 3h8l4 4v14H6z"/><path d="M14 3v4h4"/>`,
  package: `<path d="M12 2L3 7v10l9 5 9-5V7z"/><path d="M3 7l9 5 9-5"/><path d="M12 22V12"/>`,
  copy: `<rect x="9" y="9" width="11" height="11"/><path d="M5 15H4V4h11v1"/>`,
  check: `<path d="M5 12l5 5 9-10"/>`,
  alert: `<path d="M12 3L2 20h20z"/><path d="M12 10v4"/><path d="M12 17h.01"/>`,
  warning: `<path d="M12 3L2 20h20z"/><path d="M12 10v4"/><path d="M12 17h.01"/>`,
  error: `<circle cx="12" cy="12" r="9"/><path d="M9 9l6 6"/><path d="M15 9l-6 6"/>`,
  external: `<path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v6H4V6h6"/>`,
  "chevron-right": `<path d="M9 6l6 6-6 6"/>`,
  "chevron-down": `<path d="M6 9l6 6 6-6"/>`,
  "arrow-left": `<path d="M19 12H5"/><path d="M11 6l-6 6 6 6"/>`,
  "arrow-right": `<path d="M5 12h14"/><path d="M13 6l6 6-6 6"/>`,
  close: `<path d="M6 6l12 12"/><path d="M18 6L6 18"/>`,
  sparkles: `<path d="M12 3l1.8 4.2L18 9l-4.2 1.8L12 15l-1.8-4.2L6 9l4.2-1.8z"/><path d="M19 16l.8 1.8L21.5 18.5l-1.7.7L19 21l-.8-1.8-1.7-.7 1.7-.7z"/>`,
  globe: `<circle cx="12" cy="12" r="9"/><path d="M3 12h18"/><path d="M12 3a13 13 0 0 1 0 18"/><path d="M12 3a13 13 0 0 0 0 18"/>`,
  download: `<path d="M12 4v11"/><path d="M7 11l5 5 5-5"/><path d="M5 20h14"/>`,
  wrench: `<path d="M14.7 6.3a4 4 0 0 0-5.4 5.4L4 17v3h3l5.3-5.3a4 4 0 0 0 5.4-5.4l-2.7 2.7-2-2z"/>`,
  zoom: `<circle cx="11" cy="11" r="7"/><path d="M20 20l-4-4"/><path d="M11 8v6"/><path d="M8 11h6"/>`,
  shield: `<path d="M12 3l8 3v6c0 5-3.4 8.2-8 10-4.6-1.8-8-5-8-10V6z"/><path d="M9 12l2 2 4-4"/>`,
  filter: `<path d="M3 5h18l-7 8v6l-4-2v-4z"/>`,
  layers: `<path d="M12 3l9 5-9 5-9-5z"/><path d="M3 13l9 5 9-5"/><path d="M3 17l9 5 9-5"/>`,
  "check-circle": `<circle cx="12" cy="12" r="9"/><path d="M8.5 12.5l2.5 2.5 4.5-5"/>`,
  "x-circle": `<circle cx="12" cy="12" r="9"/><path d="M9.5 9.5l5 5"/><path d="M14.5 9.5l-5 5"/>`,
  trash: `<path d="M4 6h16"/><path d="M9 6V4h6v2"/><path d="M6 6l1 14h10l1-14"/>`,
  puzzle: `<path d="M9 3h6v3a2 2 0 1 1 0 4v3h3v6h-3a2 2 0 1 1-4 0H6v-3a2 2 0 1 0 0-4V6h3z"/>`,
  github: `<path d="M9 19c-4.3 1.4-4.3-2.5-6-3m12 5v-3.5c0-1 .1-1.4-.5-2 2.8-.3 5.5-1.4 5.5-6a4.6 4.6 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1.1-.3-3.5 1.3a12.3 12.3 0 0 0-6.2 0C6.5 2.8 5.4 3.1 5.4 3.1a4.2 4.2 0 0 0-.1 3.2A4.6 4.6 0 0 0 4 9.5c0 4.6 2.7 5.7 5.5 6-.6.6-.6 1.2-.5 2V21"/>`,
  history: `<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 2"/>`,
  lock: `<rect x="5" y="11" width="14" height="10"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>`,
  unlock: `<rect x="5" y="11" width="14" height="10"/><path d="M8 11V7a4 4 0 0 1 7.5-2"/>`,
  edit: `<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>`,
  restore: `<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 16v-5"/><path d="M9.5 13.5L12 11l2.5 2.5"/>`,
  sliders: `<path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/>`,
  power: `<path d="M12 3v9"/><path d="M18.4 6.6a9 9 0 1 1-12.8 0"/>`,
  eye: `<path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6z"/><circle cx="12" cy="12" r="2.5"/>`,
  "eye-off": `<path d="M17.9 17.9A10.9 10.9 0 0 1 12 18c-6.5 0-10-6-10-6a18.5 18.5 0 0 1 4.2-4.8"/><path d="M9.9 4.2A10.6 10.6 0 0 1 12 4c6.5 0 10 6 10 6a18.5 18.5 0 0 1-2.5 3.5"/><path d="M3 3l18 18"/>`,
  plus: `<path d="M12 5v14"/><path d="M5 12h14"/>`,
  "cloud-download": `<path d="M8 17l4 4 4-4"/><path d="M12 12v9"/><path d="M20.4 15.9A5 5 0 0 0 18 7h-1.3A8 8 0 1 0 4 15.2"/>`,
  terminal: `<path d="M4 17l6-5-6-5"/><path d="M12 19h8"/>`,
  brand: `<path d="M8.5 6.5V4h11v13h-3"/><rect x="4" y="7" width="12" height="13"/><rect x="12.5" y="4" width="7" height="7" fill="var(--pe-paper)" stroke="var(--pe-brick)"/><rect x="14.75" y="6.25" width="2.5" height="2.5" fill="var(--pe-brick)" stroke="none"/>`,
};

export function icon(name, cls = "") {
  const body = ICONS[name] || ICONS.file;
  const c = cls ? `ico ${cls}` : "ico";
  return `<svg class="${c}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="square" stroke-linejoin="miter" aria-hidden="true">${body}</svg>`;
}
