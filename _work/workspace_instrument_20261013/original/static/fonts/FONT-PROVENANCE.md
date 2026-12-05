# Self-hosted interface fonts

Upstream: Google Fonts official repository, `ofl/manrope/Manrope[wght].ttf` and `ofl/notosanssc/NotoSansSC[wght].ttf`. Downloaded 2026-10-01. SIL Open Font License 1.1; license copies are alongside these files. No runtime font/CDN request.

The fonts were subset to the shipped UI characters using fontTools and Brotli. Modified families are renamed Hydrogen UI Latin and Hydrogen UI SC, preserving original copyright/license metadata and variable weight axes. Missing user-supplied Chinese glyphs fall back to DengXian/Microsoft YaHei. Rebuild after adding UI copy: `_work/frontend_20261001/build_fonts.py` (isolated dependencies in `_work/frontend_20261001/fontdeps`).

Manrope: https://github.com/google/fonts/tree/main/ofl/manrope

Noto Sans SC: https://github.com/google/fonts/tree/main/ofl/notosanssc

## Home stage additions (2026-10-13)

- **Hydrogen Display SC** (`hydrogen-display-sc-300.woff2`, `hydrogen-display-sc-500.woff2`): Noto Serif CJK SC Light / Medium (Noto CJK 2.002, `notofonts/noto-cjk`), subset to the headline characters used by `static/js/home-orbit.js`, `home-experience.js` and `overview.js` plus printable ASCII. Used for home-route headings only.
- **Hydrogen UI SC Plus** (`hydrogen-ui-sc-plus-400.woff2`, `hydrogen-ui-sc-plus-600.woff2`): Noto Sans CJK SC Regular / Bold, containing only the CJK characters shipped in `static/` that the existing Hydrogen UI SC subset lacks. It sits after Hydrogen UI SC in `--font-sans`, so existing glyphs are unchanged.

Both are modified (subset, renamed) versions under the SIL Open Font License 1.1; original copyright, licence and trademark name records are preserved. Licence: `NotoCJK-OFL.txt`. Built with fontTools; rebuild after changing home copy so new characters are included with `tools/fonts/build_home_fonts.py`.
