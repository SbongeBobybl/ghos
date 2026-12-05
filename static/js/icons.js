"use strict";

/*
 * V24.7 refined local SVG icon system.
 * All icons are inline, dependency-free, and use a unified 24×24 optical grid.
 * `icon-soft` supplies the restrained duotone fill; main strokes inherit currentColor.
 */
const ICONS = {
  history: `
    <rect class="icon-soft" x="3.5" y="5.2" width="17" height="15.2" rx="3"/>
    <path d="M7.5 3.5v3.3M16.5 3.5v3.3M4 9h16"/>
    <path d="M7.2 12.2h3.2v3.2H7.2zM13.4 12.2h3.4M13.4 15.4h3.4M7.2 18.1h9.6"/>
  `,
  forecast: `
    <path class="icon-soft" d="M3.7 18.2 9.2 12l4 2.8 6.9-8v11.4z"/>
    <path d="M3.7 18.2 9.2 12l4 2.8 6.9-8"/>
    <path d="M15.8 6.8h4.3v4.3M3.7 20.4h16.6"/>
    <circle cx="9.2" cy="12" r="1.15"/><circle cx="13.2" cy="14.8" r="1.15"/>
  `,
  dayahead: `
    <circle class="icon-soft" cx="12" cy="12" r="8.5"/>
    <circle cx="12" cy="12" r="8.5"/>
    <path d="M12 7.1v5.2l3.6 2.1M6.3 4.7 4.7 6.3M17.7 4.7l1.6 1.6"/>
    <path d="M9.3 2.9h5.4"/>
  `,
  intraday: `
    <circle class="icon-soft" cx="12" cy="12" r="8.2"/>
    <path d="M4.1 11.4a8 8 0 0 1 13.3-5.3"/><path d="M17.4 3.7v4.4H13"/>
    <path d="M19.9 12.6a8 8 0 0 1-13.3 5.3"/><path d="M6.6 20.3v-4.4H11"/>
    <path d="M12 8.3v4.1l2.8 1.7"/>
  `,
  realtime: `
    <path class="icon-soft" d="M3.5 15.5h3l2.1-6.1 4 9.4 2.8-6.7h5.1v6.4h-17z"/>
    <path d="M3.5 14.4h3.2l2-5.8 4 9 2.8-6.4h5"/>
    <path d="M3.5 4v16.5h17"/>
  `,
  renewable: `
    <circle class="icon-soft" cx="7.5" cy="7.6" r="4.1"/>
    <circle cx="7.5" cy="7.6" r="2.6"/>
    <path d="M7.5 2.2v1.7M7.5 11.3V13M2.1 7.6h1.7M11.2 7.6h1.7M3.7 3.8l1.2 1.2M10.1 10.2l1.2 1.2M11.3 3.8 10.1 5M4.9 10.2l-1.2 1.2"/>
    <path d="M16.2 21v-7.5M16.2 13.5l4-2.2M16.2 13.5l-3.5-3.1M16.2 13.5l3.1 3.2"/>
    <circle cx="16.2" cy="13.5" r="1"/>
  `,
  wind: `
    <circle class="icon-soft" cx="12" cy="10.5" r="3"/>
    <circle cx="12" cy="10.5" r="1.15"/>
    <path d="M12 9.3c.9-3.5 2.4-5.8 4.6-6.7.6 2.5-.5 5.1-3.4 7.1M13 11.2c3.4.9 5.8 2.5 6.7 4.6-2.5.7-5.1-.5-7.1-3.4M11.1 11.4c-.9 3.4-2.5 5.8-4.6 6.7-.7-2.5.5-5.1 3.4-7.1"/>
    <path d="M12 12v9M9.6 21h4.8"/>
  `,
  solar: `
    <path class="icon-soft" d="M5 10.2h14l1.8 8.2H3.2z"/>
    <path d="M5 10.2h14l1.8 8.2H3.2zM7.2 10.2l-.8 8.2M11 10.2l-.3 8.2M14.8 10.2l.4 8.2M18.6 10.2l.9 8.2M4.2 14.3h15.6"/>
    <circle cx="12" cy="5.2" r="2.1"/><path d="M12 1.9v1M12 7.4v1M8.7 5.2h-1M16.3 5.2h-1M9.7 2.9 9 2.2M15 8.2l-.7-.7M14.3 2.9l.7-.7M9 8.2l.7-.7"/>
  `,
  grid: `
    <path class="icon-soft" d="M8 9h8l2 11H6z"/>
    <path d="M5 20h14M7 20l1.5-11h7L17 20M8.5 9l1.4-5h4.2l1.4 5M7.6 13h8.8M7 16.5h10M10.2 4h3.6"/>
    <path d="M9 13 6.5 20M15 13l2.5 7"/>
  `,
  hydrogen: `
    <path class="icon-soft" d="M12 2.8c-4.1 5.2-6.2 8.2-6.2 11.2a6.2 6.2 0 0 0 12.4 0c0-3-2.1-6-6.2-11.2z"/>
    <path d="M12 2.8c-4.1 5.2-6.2 8.2-6.2 11.2a6.2 6.2 0 0 0 12.4 0c0-3-2.1-6-6.2-11.2z"/>
    <path d="M8.8 14.5h6.4M10 12.2v4.6M14 12.2v4.6"/>
  `,
  storage: `
    <rect class="icon-soft" x="5.8" y="5" width="12.4" height="16" rx="2.4"/>
    <rect x="5.8" y="5" width="12.4" height="16" rx="2.4"/>
    <path d="M9.1 5V2.7h5.8V5M9 10h6M9 14h6M9 18h4"/>
    <path d="M18.2 9.2h1.5v7.5h-1.5"/>
  `,
  load: `
    <path class="icon-soft" d="M5.2 17.8h13.6l-2.2-3.2H7.4z"/>
    <path d="M4 19.4h16M6.2 16.1h11.6M8.2 12.8h7.6M10.2 9.5h3.6M12 3.3v6.2"/>
  `,
  branch: `
    <circle class="icon-soft" cx="5" cy="12" r="3"/><circle class="icon-soft" cx="19" cy="12" r="3"/>
    <circle cx="5" cy="12" r="2.3"/><circle cx="19" cy="12" r="2.3"/><path d="M7.3 12h9.4"/>
  `,
  bus: `
    <circle class="icon-soft" cx="12" cy="12" r="5"/>
    <circle cx="12" cy="12" r="4.5"/><path d="M12 2.2v5.3M12 16.5v5.3M2.2 12h5.3M16.5 12h5.3"/>
    <circle cx="12" cy="12" r="1.2"/>
  `,
  gauge: `
    <path class="icon-soft" d="M4 16.7a8.6 8.6 0 1 1 16 0z"/>
    <path d="M4 16.7a8.6 8.6 0 1 1 16 0M7.1 15.8h9.8M12 13.8l3.6-5"/>
    <circle cx="12" cy="13.8" r="1.35"/>
  `,
  pareto: `
    <path class="icon-soft" d="M4 18.5V5.5h16v13z"/>
    <path d="M4 4v16h16M7 16.5l3-4.1 3 1.6 4.3-6"/>
    <circle cx="7" cy="16.5" r="1.25"/><circle cx="10" cy="12.4" r="1.25"/><circle cx="13" cy="14" r="1.25"/><circle cx="17.3" cy="8" r="1.25"/>
  `,
  target: `
    <circle class="icon-soft" cx="12" cy="12" r="8.4"/>
    <circle cx="12" cy="12" r="8.4"/><circle cx="12" cy="12" r="4.6"/><circle cx="12" cy="12" r="1.5"/>
    <path d="M15.4 8.6 20.6 3.4M17.2 3.4h3.4v3.4"/>
  `,
  shieldCheck: `
    <path class="icon-soft" d="M12 2.7 19 5.5v5.8c0 4.7-2.7 8.1-7 10-4.3-1.9-7-5.3-7-10V5.5z"/>
    <path d="M12 2.7 19 5.5v5.8c0 4.7-2.7 8.1-7 10-4.3-1.9-7-5.3-7-10V5.5z"/>
    <path d="m8.6 11.8 2.2 2.2 4.8-5"/>
  `,
  play: `
    <circle class="icon-soft" cx="12" cy="12" r="9"/>
    <circle cx="12" cy="12" r="8.5"/><path class="icon-play-fill" d="m10 8.5 5.6 3.5-5.6 3.5z"/>
  `,
  database: `
    <ellipse class="icon-soft" cx="12" cy="5.7" rx="7.4" ry="3.1"/>
    <ellipse cx="12" cy="5.7" rx="7.4" ry="3.1"/><path d="M4.6 5.7v6.1c0 1.7 3.3 3.1 7.4 3.1s7.4-1.4 7.4-3.1V5.7M4.6 11.8v6.1c0 1.7 3.3 3.1 7.4 3.1s7.4-1.4 7.4-3.1v-6.1"/>
  `,
  certificate: `
    <path class="icon-soft" d="M6 3.5h9.2l2.8 2.8v9.2H6z"/>
    <path d="M6 3.5h9.2l2.8 2.8v9.2H6zM15 3.5v3h3M8.8 9h6.4M8.8 12h4"/>
    <circle cx="15.7" cy="17.4" r="3"/><path d="m14.3 20.1-.4 2.1 1.8-1 1.8 1-.4-2.1"/>
  `,
  settings: `
    <circle class="icon-soft" cx="12" cy="12" r="4"/>
    <circle cx="12" cy="12" r="3"/><path d="M19.3 13.4a7.6 7.6 0 0 0 0-2.8l2-1.5-2-3.4-2.5 1a8 8 0 0 0-2.4-1.4L14 2.6h-4l-.4 2.7a8 8 0 0 0-2.4 1.4l-2.5-1-2 3.4 2 1.5a7.6 7.6 0 0 0 0 2.8l-2 1.5 2 3.4 2.5-1a8 8 0 0 0 2.4 1.4l.4 2.7h4l.4-2.7a8 8 0 0 0 2.4-1.4l2.5 1 2-3.4z"/>
  `,
  layers: `
    <path class="icon-soft" d="m12 3 8.4 4.4L12 12 3.6 7.4z"/>
    <path d="m12 3 8.4 4.4L12 12 3.6 7.4zM4.6 11.4 12 15.3l7.4-3.9M4.6 15.4 12 19.3l7.4-3.9"/>
  `,
  check: `
    <circle class="icon-soft" cx="12" cy="12" r="9"/>
    <circle cx="12" cy="12" r="8.5"/><path d="m7.7 12.1 2.8 2.8 5.9-6"/>
  `,
  arrowLeft: `<path d="M19.5 12H5M10 6.8 4.8 12 10 17.2"/>`,
  arrowRight: `<path d="M4.5 12H19M14 6.8l5.2 5.2-5.2 5.2"/>`,
  sparkle: `<path class="icon-soft" d="m12 3 1.5 4.7L18 9.2l-4.5 1.6L12 15.5l-1.5-4.7L6 9.2l4.5-1.5z"/><path d="m12 3 1.5 4.7L18 9.2l-4.5 1.6L12 15.5l-1.5-4.7L6 9.2l4.5-1.5zM18.5 15.8l.8 2.3 2.2.8-2.2.8-.8 2.3-.8-2.3-2.2-.8 2.2-.8z"/>`,
};

export function icon(name, className = "") {
  const body = ICONS[name] || ICONS.grid;
  return `<svg class="ui-icon ui-icon-refined ${className}" viewBox="0 0 24 24" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.55" stroke-linecap="round" stroke-linejoin="round">${body}</svg>`;
}
