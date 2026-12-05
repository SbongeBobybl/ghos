"""Rebuild the home-stage font subsets after changing home copy.

Requires: pip install fonttools brotli
Sources (OFL 1.1, https://github.com/notofonts/noto-cjk): Noto Serif CJK SC Light/Medium and
Noto Sans CJK SC Regular/Bold, as .otf or .ttc. Example:

  python tools/fonts/build_home_fonts.py --static static ^
    --serif-light NotoSerifCJKsc-Light.otf --serif-medium NotoSerifCJKsc-Medium.otf ^
    --sans-regular NotoSansCJKsc-Regular.otf --sans-bold NotoSansCJKsc-Bold.otf

Outputs (static/fonts): hydrogen-display-sc-300/500.woff2 (headline characters from the home
modules) and hydrogen-ui-sc-plus-400/600.woff2 (CJK characters used in static/ that the existing
Hydrogen UI SC subset lacks). Families are renamed; copyright/licence/trademark records are kept.
"""
import argparse, pathlib, re
from fontTools import subset
from fontTools.ttLib import TTCollection, TTFont

CJK = re.compile(r'[　-〿㐀-鿿＀-￯—‘-”·]')
PUNCT = [0xa0, 0xb7, 0x2013, 0x2014, 0x2018, 0x2019, 0x201c, 0x201d, 0x2026, 0x2192, 0x2197, 0x3001, 0x3002, 0xff0c, 0xff1a, 0xff1b, 0xff08, 0xff09]


def load(path):
    path = str(path)
    if path.lower().endswith(('.ttc', '.otc')):
        for font in TTCollection(path).fonts:
            if 'SC' in (font['name'].getDebugName(1) or ''):
                return font
        raise SystemExit(f'no SC face in {path}')
    return TTFont(path)


def rename(font, family, weight_name):
    name = font['name']
    ps = (family + '-' + weight_name).replace(' ', '')
    for nid in (1, 2, 3, 4, 6, 16, 17, 21, 22):
        name.removeNames(nameID=nid)
    for nid, val in ((1, family), (2, 'Regular'), (3, f'{ps};modified-subset'), (4, f'{family} {weight_name}'), (6, ps), (16, family), (17, weight_name)):
        name.setName(val, nid, 3, 1, 0x409)
        name.setName(val, nid, 1, 0, 0)


def build(source, chars, out, family, weight_name, latin=True):
    opts = subset.Options()
    opts.flavor = 'woff2'
    opts.layout_features = ['kern', 'palt', 'vpal', 'liga', 'locl', 'tnum', 'pnum']
    opts.name_IDs = ['*']; opts.name_languages = ['*']; opts.notdef_outline = True; opts.hinting = False; opts.desubroutinize = True
    unicodes = [ord(c) for c in sorted(set(chars))]
    if latin:
        unicodes += list(range(0x20, 0x7f)) + PUNCT
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=unicodes)
    font = load(source)
    sub.subset(font)
    rename(font, family, weight_name)
    font.flavor = 'woff2'
    font.save(str(out))
    print(f'{out.name}: {out.stat().st_size / 1024:.1f} KB, {len(set(chars))} CJK characters')


def chars_in(paths):
    found = set()
    for path in paths:
        found |= set(CJK.findall(pathlib.Path(path).read_text(encoding='utf-8')))
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--static', default='static')
    for flag in ('serif-light', 'serif-medium', 'sans-regular', 'sans-bold'):
        ap.add_argument(f'--{flag}', required=True)
    a = ap.parse_args()
    static = pathlib.Path(a.static); fonts = static / 'fonts'; js = static / 'js'
    display = chars_in([js / 'home-orbit.js', js / 'home-experience.js', js / 'overview.js'])
    existing = {chr(c) for c in TTFont(str(fonts / 'hydrogen-ui-sc.woff2')).getBestCmap()}
    missing = chars_in(list(js.glob('*.js')) + [static / 'index.html']) - existing
    build(a.serif_light, display, fonts / 'hydrogen-display-sc-300.woff2', 'Hydrogen Display SC', 'Light')
    build(a.serif_medium, display, fonts / 'hydrogen-display-sc-500.woff2', 'Hydrogen Display SC', 'Medium')
    build(a.sans_regular, missing, fonts / 'hydrogen-ui-sc-plus-400.woff2', 'Hydrogen UI SC Plus', 'Regular', latin=False)
    build(a.sans_bold, missing, fonts / 'hydrogen-ui-sc-plus-600.woff2', 'Hydrogen UI SC Plus', 'Bold', latin=False)


if __name__ == '__main__':
    main()
