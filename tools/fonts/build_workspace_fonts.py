"""Rebuild the workspace headline font subset after changing workspace copy.

The home stage ships Hydrogen Display SC, a Noto Serif CJK SC subset that only holds the
characters of the three home modules. Workspace headings use the same serif, so this adds
Hydrogen Display SC Plus: the remaining CJK characters shipped in static/. It sits after
Hydrogen Display SC in the font stack, so home glyphs are unchanged.

Requires: pip install fonttools  (WOFF output uses zlib from the standard library)
Source (OFL 1.1): Noto Serif SC variable font, version 2.002. Windows 11 installs it as
C:\\Windows\\Fonts\\NotoSerifSC-VF.ttf; otherwise take it from
https://github.com/google/fonts/tree/main/ofl/notoserifsc. Example:

  python tools/fonts/build_workspace_fonts.py --static static ^
    --serif-variable C:\\Windows\\Fonts\\NotoSerifSC-VF.ttf

Outputs (static/fonts): hydrogen-display-sc-plus-300.woff and hydrogen-display-sc-plus-500.woff.
The family is renamed; copyright, licence and trademark records are kept.
"""
import argparse, pathlib
from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

from build_home_fonts import CJK, chars_in, rename

HOME_MODULES = ('home-orbit.js', 'home-experience.js', 'overview.js')
WEIGHTS = ((300, 'Light'), (500, 'Medium'))


def workspace_chars(static):
    """CJK characters shipped in static/ that the home display subset was not built from."""
    js = static / 'js'
    shipped = chars_in(sorted(js.glob('*.js')) + [static / 'index.html'])
    return shipped - chars_in([js / name for name in HOME_MODULES])


def build(source, chars, out, weight, weight_name):
    opts = subset.Options()
    opts.layout_features = ['kern', 'palt', 'vpal', 'liga', 'locl']
    opts.name_IDs = ['*']; opts.name_languages = ['*']; opts.notdef_outline = True; opts.hinting = False
    font = TTFont(str(source))
    sub = subset.Subsetter(opts)
    sub.populate(unicodes=[ord(c) for c in sorted(chars)])
    sub.subset(font)  # subset first: instancing the full 31 000-glyph font is slow
    font = instancer.instantiateVariableFont(font, {'wght': weight})
    rename(font, 'Hydrogen Display SC Plus', weight_name)
    font['OS/2'].usWeightClass = weight
    font.flavor = 'woff'
    font.save(str(out))
    print(f'{out.name}: {out.stat().st_size / 1024:.1f} KB, {len(chars)} CJK characters')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--static', default='static')
    ap.add_argument('--serif-variable', required=True)
    a = ap.parse_args()
    static = pathlib.Path(a.static)
    chars = workspace_chars(static)
    for weight, weight_name in WEIGHTS:
        build(a.serif_variable, chars, static / 'fonts' / f'hydrogen-display-sc-plus-{weight}.woff', weight, weight_name)


if __name__ == '__main__':
    main()
