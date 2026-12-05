"""Re-encode downloaded source photographs for the platform.

Usage: python -I tools/assets/convert_photos.py <download dir> static/assets/photo
Requires Pillow. Sources and licences are listed in static/assets/photo/PHOTO-SOURCES.md; the
download directory holds one JPEG per entry below, named <key>.jpg.
"""
import pathlib
import sys

from PIL import Image

SRC, OUT = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
# key: (target width, aspect w/h, vertical focus 0..1, WebP quality, horizontal span kept)
PLAN = {
    # home stage (light / dark theme)
    'hero-fog-turbines': (2400, 16 / 10, 0.50, 92, (0.0, 1.0)),
    'ridges-mist': (2400, 16 / 10, 0.52, 90, (0.0, 1.0)),
    # page headers: shown on the right of the masthead, 2:1
    'wind-solar-aerial': (1600, 2.0, 0.50, 80, (0.0, 1.0)),
    'weather-station': (1600, 2.0, 0.26, 80, (0.0, 1.0)),
    'distribution-transformers': (1600, 2.0, 0.38, 82, (0.0, 1.0)),
    'control-room': (1600, 2.0, 0.52, 80, (0.0, 1.0)),
    'turbine-clouds': (1600, 2.0, 0.44, 80, (0.0, 1.0)),
    'solar-rows': (1400, 2.0, 0.50, 62, (0.0, 1.0)),
    'process-piping': (1600, 2.0, 0.50, 82, (0.0, 1.0)),
    'storm-wind-farm': (1600, 2.0, 0.66, 82, (0.0, 1.0)),
    'server-aisle': (1600, 2.0, 0.50, 80, (0.0, 1.0)),
}
OUT.mkdir(parents=True, exist_ok=True)
for name, (width, aspect, focus, quality, (x0, x1)) in PLAN.items():
    if not (SRC / f'{name}.jpg').is_file():
        print(f'{name}: no source in {SRC}, kept as is')
        continue
    image = Image.open(SRC / f'{name}.jpg').convert('RGB')
    full_w, h = image.size
    image = image.crop((round(full_w * x0), 0, round(full_w * x1), h))
    w = image.size[0]
    crop_h = min(h, round(w / aspect))
    top = max(0, min(h - crop_h, round(h * focus - crop_h / 2)))
    image = image.crop((0, top, w, top + crop_h))
    if w > width:
        image = image.resize((width, round(crop_h * width / w)), Image.LANCZOS)
    target = OUT / f'{name}.webp'
    image.save(target, 'WEBP', quality=quality, method=6)
    print(f'{name}: source {full_w}x{h} -> {image.size[0]}x{image.size[1]}, {target.stat().st_size / 1024:.0f} KB')
