# Self-hosted interface fonts

Upstream: Google Fonts official repository, `ofl/manrope/Manrope[wght].ttf` and `ofl/notosanssc/NotoSansSC[wght].ttf`. Downloaded 2026-10-01. SIL Open Font License 1.1; license copies are alongside these files. No runtime font/CDN request.

The fonts were subset to the shipped UI characters using fontTools and Brotli. Modified families are renamed Hydrogen UI Latin and Hydrogen UI SC, preserving original copyright/license metadata and variable weight axes. Missing user-supplied Chinese glyphs fall back to DengXian/Microsoft YaHei. Rebuild after adding UI copy: `_work/frontend_20261001/build_fonts.py` (isolated dependencies in `_work/frontend_20261001/fontdeps`).

Manrope: https://github.com/google/fonts/tree/main/ofl/manrope

Noto Sans SC: https://github.com/google/fonts/tree/main/ofl/notosanssc

## Home stage additions (2026-10-13)

- **Hydrogen Display SC** (`hydrogen-display-sc-300.woff2`, `hydrogen-display-sc-500.woff2`): Noto Serif CJK SC Light / Medium (Noto CJK 2.002, `notofonts/noto-cjk`), subset to the headline characters used by `static/js/home-orbit.js`, `home-experience.js` and `overview.js` plus printable ASCII. Used for home-route headings only.
- **Hydrogen UI SC Plus** (`hydrogen-ui-sc-plus-400.woff2`, `hydrogen-ui-sc-plus-600.woff2`): Noto Sans CJK SC Regular / Bold, containing only the CJK characters shipped in `static/` that the existing Hydrogen UI SC subset lacks. It sits after Hydrogen UI SC in `--font-sans`, so existing glyphs are unchanged.

Both are modified (subset, renamed) versions under the SIL Open Font License 1.1; original copyright, licence and trademark name records are preserved. Licence: `NotoCJK-OFL.txt`. Built with fontTools; rebuild after changing home copy so new characters are included with `tools/fonts/build_home_fonts.py`.

## Workspace additions (2026-10-13)

- **Hydrogen Display SC Plus** (`hydrogen-display-sc-plus-300.woff`, `hydrogen-display-sc-plus-500.woff`): Noto Serif SC variable font, version 2.002 (`NotoSerifSC-VF.ttf` as installed by Windows 11; upstream `google/fonts`, `ofl/notoserifsc`), instanced at weights 300 and 500 and subset to the 400 CJK characters shipped in `static/js/*.js` and `static/index.html` that the home modules do not use. It sits after Hydrogen Display SC in `--gxw-serif`, so home glyphs are unchanged and workspace headings no longer mix typefaces.

Modified (instanced, subset, renamed) under the SIL Open Font License 1.1; original copyright, licence and trademark name records are preserved. Licence: `NotoCJK-OFL.txt`. WOFF rather than WOFF2 because the build machine had fontTools without Brotli; no download was needed. Rebuild after changing workspace copy with `tools/fonts/build_workspace_fonts.py`. Text that comes from data (scenario names, run identifiers) is deliberately kept in the UI sans, because its characters cannot be known when the subset is built.
