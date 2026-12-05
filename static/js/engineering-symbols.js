"use strict";

// One 64 px drawing grid, 8 px safety margin and a common 56 px baseline.
// These are equipment pictograms, not electrical single-line diagram symbols.
// Wind blades repeat exactly about (32, 23); the tower is never rotated.
const blade = "M32 23C31 19 31 13 32 7C34 9 35 12 34 16L32 23Z";
const symbols = {
  renewable: `<g class="engineering-rotor"><path d="${blade}"/><path d="${blade}" transform="rotate(120 32 23)"/><path d="${blade}" transform="rotate(240 32 23)"/><circle cx="32" cy="23" r="2.5"/></g><path d="M30 26 28 56h8l-2-30M24 56h16"/>`,
  grid: `<path d="M32 8 21 56M32 8l11 48M16 56h32M22 19h20M18 31h28M24 19l15 12M40 19 25 31M25 31l15 13M39 31 24 44M24 44h16"/>`,
  network: `<rect x="9" y="20" width="46" height="34" rx="2"/><path d="M24 20v34M40 20v34M8 56h48M16 20V12h32v8M32 8v12M14 30h5M29 30h6M45 30h5M14 40h5M29 40h6M45 40h5"/>`,
  load: `<path d="M12 56V20h18V9h22v47M8 56h48M30 20v36M18 28h6M18 36h6M18 44h6M36 17h10M36 25h10M36 33h10M37 56V43h8v13"/>`,
  electrolysis: `<rect x="10" y="21" width="44" height="29" rx="2"/><path d="M18 27v17M25 27v17M32 27v17M39 27v17M46 27v17M8 35h2M54 35h2M20 50v6M44 50v6M16 56h8M40 56h8M18 21v-7M46 21v-7M14 12h8M42 12h8M46 8v8"/>`,
  storage: `<rect x="8" y="22" width="48" height="26" rx="13"/><path d="M20 48v8M44 48v8M16 56h32M32 22V12M27 12h10M29 16h6M24 29v12M33 29v12M24 35h9M37 36c0-3 5-3 5 0 0 2-5 3-5 6h5"/>`,
  demand: `<path d="M12 56V28h18V9h22v47M8 56h48M30 28v28M18 36h6M18 44h6M36 17h10M36 25h10M36 33h10M37 56V43h8v13M9 17h13M18 13l4 4-4 4"/>`,
};

export function engineeringSymbol(kind) {
  return `<svg class="engineering-symbol" viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${symbols[kind] || symbols.network}</svg>`;
}
