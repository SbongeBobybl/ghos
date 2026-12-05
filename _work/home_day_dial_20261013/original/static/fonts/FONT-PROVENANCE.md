# Self-hosted interface fonts

Upstream: Google Fonts official repository, `ofl/manrope/Manrope[wght].ttf` and `ofl/notosanssc/NotoSansSC[wght].ttf`. Downloaded 2026-10-01. SIL Open Font License 1.1; license copies are alongside these files. No runtime font/CDN request.

The fonts were subset to the shipped UI characters using fontTools and Brotli. Modified families are renamed Hydrogen UI Latin and Hydrogen UI SC, preserving original copyright/license metadata and variable weight axes. Missing user-supplied Chinese glyphs fall back to DengXian/Microsoft YaHei. Rebuild after adding UI copy: `_work/frontend_20261001/build_fonts.py` (isolated dependencies in `_work/frontend_20261001/fontdeps`).

Manrope: https://github.com/google/fonts/tree/main/ofl/manrope

Noto Sans SC: https://github.com/google/fonts/tree/main/ofl/notosanssc
