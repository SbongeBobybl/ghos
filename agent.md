# Agent handoff — GHOS platform front end

Written 2026-10-13 for whichever agent continues this work. Read this first, then
`docs/HOME_DAY_DIAL.md` (homepage) and `docs/WORKSPACE_INSTRUMENT.md` (all other pages).

## What the owner asked for

1. The homepage was redesigned first (the "day dial", by a previous Cowork session). The owner likes its animation; treat its layout and motion as finished. The only homepage change since is the background photograph the owner asked for.
2. Carry that look onto the other pages: advanced UI, animation and interaction, but restrained and scientific — "like NASA and Apple".
3. Feedback: **the front end has too much redundant text.** Prefer fewer words; one statement per fact.
4. Feedback: **too few image materials.** The owner asked for Unsplash-style photography to decorate the whole platform, above all a good background for the homepage stage.

## State of the work

Done and verified in a browser:

- All nine non-home routes (`scenarios`, `devices`, `topology`, `optimizer`, `multiscale`, `results`, `comparison`, `stress`, `history`) use the home language: paper canvas, graphite ink, gold hairlines, serif titles, thin tabular figures, cut-corner primary buttons.
- Motion: one entrance per route visit, scroll reveal for blocks below the fold, a gold tab line that slides between tabs, hour marks on the two time scrubbers. All of it obeys the platform motion switch and `prefers-reduced-motion`.
- First copy-reduction pass ("Quiet copy" section of the stylesheet).
- Photography: 11 Unsplash photos, self-hosted in `static/assets/photo/` with sources in `PHOTO-SOURCES.md`. Homepage stage has a blended photo layer (`.gx-photo`, light and dark variants). Each other page shows a photo of its own subject on the right of its masthead ("Atmosphere" section, `.app-stage::before`). The owner rejected a first, generic and washed-out set as "too ugly"; the replacement set (2026-10-14) was chosen per page and is shown clearly.
- `node --test tests/*.test.mjs` → 145 pass; engine suites (`test_intraday_feedback_bounds`, `test_native_engine_regressions`, `test_rolling_progress`, `test_realtime_state_contract`, `test_native_inventory_bounds`, `test_compute_chain_boundaries`, `test_native_parallel`) and `test_repository_hygiene` pass.

Nothing is committed. `git status` also shows the previous session's uncommitted homepage work; that is expected. Do not `git checkout` shared files such as `static/index.html` or `static/js/router.js` — you would lose the homepage too. Pre-change copies are in `_work/workspace_instrument_20261013/original/`.

## Files that matter

| File | Role |
|---|---|
| `static/css/workspace-instrument.css` | Every visual rule for the nine pages. ~800 lines, one section per page, then Quiet copy, Dark theme, Entrance, Narrow screens |
| `static/js/workspace-instrument.js` | Entrance, scroll reveal, tab line, scrubber marks. Decoration only |
| `tests/workspace_instrument.test.mjs` | Contracts for both files, including what copy may be hidden |
| `tools/fonts/build_workspace_fonts.py` | Rebuilds the serif subset for workspace headings |
| `docs/WORKSPACE_INSTRUMENT.md` | Owner-facing notes, verification record, rollback |

Small edits elsewhere: `static/index.html` (one `<link>`), `static/js/router.js` (import + one call), `static/js/charts.js` (donut centre value was invisible in dark theme), `static/js/devices.js` (`metaTail`: status line no longer repeats "暂无数据"), `static/js/state.js` (`setTheme` writes the theme attribute before notifying listeners, so the home wind canvas follows a live theme switch), `static/js/home-orbit.js` (one `.gx-photo` element), `static/css/home-orbit.css` (`--gx-photo*` tokens, `.gx-photo` rule, header hairline fix).

## Rules that will bite you

- **Cascade.** There are 20 older stylesheets full of `!important`. The new file puts its rules in `@layer gxw` and marks them `!important`; layered important beats unlayered important, so specificity does not matter. Consequences: a declaration in this file *without* `!important` usually loses; `@keyframes` cannot animate a property that is `!important` on the same element, so entrances are transitions between attribute states (`data-gxw-enter`, `data-gxw-rise`). A test forbids `@keyframes` in this file.
- **Scope.** Every selector must exclude the overview route (`:not([data-route-page="overview"])` or a named route). A test checks this.
- **Stylesheet order is a tested contract** (`tests/header_navigation.test.mjs`): `home-orbit.css` → `workspace-instrument.css` → `header-navigation.css` last.
- **Three older layout files** (`workspace-layout.css`, `workspace-detail-layout.css`, `workspace-lab-layout.css`) are forbidden by test from using animation, transform, opacity or `display:none`. Leave them alone; put changes in the instrument file.
- **Honesty contracts.** This is a research tool; several tests assert that caveats exist ("采用后 AC 校核", "非现场实测", rolling voltage is a linear approximation, and so on). Never hide a value, unit, data-source mark or accuracy caveat. The Quiet copy test lists selectors that must stay visible.
- **Fonts.** The serif display font is a subset. `Hydrogen Display SC` holds only homepage characters; `Hydrogen Display SC Plus` holds the rest of the characters found in `static/js/*.js` and `index.html`. If you add or change CJK heading text, rerun `tools/fonts/build_workspace_fonts.py` (needs `fonttools`; source font is `C:\Windows\Fonts\NotoSerifSC-VF.ttf`). Text that comes from data (scenario names, run ids) is kept in the sans UI font on purpose.
- **No CDN, no external assets, no new dependencies.** Everything is self-hosted, vanilla ES modules.
- **Photos.** The home wind canvas is opaque WebGL (it paints its own paper), so nothing placed under it shows; the photo is a layer above it using `mix-blend-mode` (multiply by day, dimmed + screen at night). New photos must be free-licence (not Unsplash+), saved locally as WebP via `tools/assets/convert_photos.py`, listed in `PHOTO-SOURCES.md` (a test checks every referenced file has a source row), and free of third-party logos — one tank photo was cropped for that reason. Unsplash blocks headless browsers with bot protection; do not try to get around it — browse it in the built-in browser pane, and ask the owner before downloading files.
- **Do not write test runs into `var/`** (the owner's real archive). See below.

## How to look at the pages safely

The owner's instance runs on port 8000 from `START_PLATFORM.bat` and writes to `var/`. For verification, start a second backend with its own data directory:

```bash
HGP_DATA_DIR=<scratch dir> PORT=8137 ./.venv_runtime/Scripts/python.exe app.py
```

Static files are served `no-cache`, so edits show on reload. App state is in memory (plus `sessionStorage` for the forecast), so a reload loses results. To see populated pages, drive the UI in this order: `multiscale` → `#loadSimulationHistory` → `#runForecast` (~40 s) → `optimizer` → `#runDispatch` (~6 s) → `multiscale` → open `details.rolling-options` → `#runMultiscale` (~12 s) → `stress` → `#runStress` → `comparison` → `#runStructureComparison`. State can be read in the page with `import('/static/js/state.js').then(m => m.store.get())`.

Screenshots were taken with headless Edge over the DevTools protocol (Node 24 has a built-in WebSocket, so no packages were installed). Blocks below the fold stay hidden until scrolled into view, so scroll the page before a full-page capture.

## What is left

Ordered by value.

1. **Second copy pass, in the templates.** The Quiet copy section hides repeats with CSS; the strings still ship in the page modules. Deleting them at the source is cleaner. Check each string against `tests/` first (several are asserted). Known repeats still on screen:
   - `optimizer.js`: "采用后 AC 校核" on every Pareto row — asserted by `engineering_refinement.test.mjs`, so it needs a design that states it once (for example in the list header) *and* a test update agreed with the owner.
   - Chart axis titles drawn on canvas are English ("Time (h)", "Value (kW)", "Power (kW)") next to Chinese legends; they live in `charts.js` call sites.
   - `results.js`: KPI tiles, the Pareto objective stack and the closing metric strip repeat some figures (cost, curtailment, minimum voltage).
   - `history.js`: status code appears in the card head, the certificate grid and the table.
   - `scenarios.js`: `.scenario-code` ("S01") sits above a name that starts with the same code.
2. **Verify what was not checked** (listed in `docs/WORKSPACE_INSTRUMENT.md`): masthead photos on the pages other than scenarios and optimizer, photos at phone width and in dark theme on workspace pages, dark theme and phone width after the copy pass, keyboard walk-through, print report, Firefox/Safari, `GHOS.exe`.
   The homepage lower sections (capability gallery, platform intro) still use the older user-supplied photos whose licence is unrecorded (`static/assets/hydrogen-v3/USAGE.md`); replacing them with credited photos is an open option the owner has not asked for.
3. **Dark theme polish.** Line and bar charts draw dark ink on a white canvas, so they stay white plates in dark mode. Making them theme-aware means changing `chartPalette()` in `charts.js` and every hard-coded series colour — a real task, not a tweak.
4. **Scenario editor tabs** (`时序数据`, `设备参数`): styled by the shared rules only; the 24-row input table and device cards could use the ruled-ledger treatment.
5. **Developer tools on the devices page** (inside the collapsed disclosure): untouched.

## Design vocabulary (reuse, do not invent)

Tokens come from `static/css/home-orbit.css` (`--gx-*`) and the top of the instrument file (`--gxw-*`).

- Canvas `--gx-bg`; plates `--gxw-plate` with a 1 px `--gx-line` border, 8 px radius, a 24 px gold tick on the top edge (`--gxw-tick`), no shadow at rest.
- Text: `--gx-fg`, `--gxw-fg-2` (secondary), `--gxw-fg-3` (labels; 4.7:1 on the canvas). Do not use `--gx-fg-faint` for small text on these pages; it fails contrast.
- Titles: `--gxw-serif`, weight 300 for the masthead, 500 for plate heads. Figures: sans, weight 200, tabular numerals.
- Gold (`--gx-gold`) marks position and selection only: active nav, tab line, selected row rule, scrubber pointer. Never for decoration at large.
- Figure rows are ruled ledgers (top rule strong, hairlines between cells), not boxes.
- Primary action: ink fill, cut corners (`clip-path`), focus ring drawn inside. Secondary: quiet fill. Links: gold underline that shortens on hover.
- Empty state: the dial's tick ring with no data rings.
- Easing `--gx-ease`; entrances 0.9–1.15 s, 70 ms stagger, capped at 8 steps.


## Native engine 2.0.8 (rolling stage)

The owner reported the rolling stage aborting ("已中止 … 18:30 违反节点电压下限"). Root cause: in live mode the "actual" series comes from weather-model data for the configured site (e.g. 154 kW wind at 18:30 against a ~1,400 kW forecast trained on the simulation sample), at evening peak load. No admissible electrolyzer action could keep the linear-network voltage above `planning_v_min_pu` (0.958), and the engine failed closed for the whole day. Day-ahead and MPC use the same network model and limits; the inputs differ, not the constraints.

Fix (`cpp_engine/src/interval_safety.hpp`, `main.cpp`): actuator limits and tank bounds stay hard; network limits and the reachability reserve are state limits. When the interval redispatch finds no admissible action inside them, it executes the least-violating admissible action, marks the window `BEST_EFFORT_LIMIT_SUPPORT` / `final_execution_feasible: false`, adds it to `limit_violations`, sets `limits_respected: false`, and continues. The page shows `limitViolationNotice` (`multiscale.js`). Details and the reproduction are in `docs/ROLLING_CONTROL.md`.

Building: no compiler is on PATH. `cpp_engine/build_native_engine.ps1` falls back to downloading LLVM-MinGW (~900 MB) into `cpp_engine/.toolchain-cache`; the owner approved that once on 2026-10-13 and the cache was deleted afterwards. Visual Studio 2022 Community is installed (MSVC `cl.exe` and a bundled clang++), but the bundled clang++ fails to link outside a developer prompt. Ask before triggering the download again. After a build, run `cpp_engine/prepare_native_engine.ps1` to write `var/engine_ready_<version>.flag`. The 2.0.7 binary is backed up in `_work/rolling_best_effort_20261013/original/`.