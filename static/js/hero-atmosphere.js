// Optical atmosphere only: these paths never represent computed power or telemetry.
export function heroAtmosphere() {
  const paths = [
    'M-40 110 C120 10 210 95 360 205 S580 340 800 190',
    'M-40 170 C130 90 240 145 365 210 S620 260 800 340',
    'M-40 310 C140 370 210 330 365 215 S595 70 800 125',
    'M-40 385 C105 440 255 365 368 222 S640 180 800 40',
  ];
  return `<div class="hero-optics" aria-hidden="true">
    <canvas class="hero-atmosphere-canvas" data-decorative="true" aria-hidden="true"></canvas>
    <svg class="hero-current-field" viewBox="0 0 760 460" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="home-optic-spectrum" x1="0" y1="90" x2="760" y2="330" gradientUnits="userSpaceOnUse"><stop stop-color="#89dfce" stop-opacity="0"/><stop offset=".32" stop-color="#a9e8df" stop-opacity=".5"/><stop offset=".67" stop-color="#effffa" stop-opacity=".8"/><stop offset="1" stop-color="#a9c9ef" stop-opacity="0"/></linearGradient>
      </defs>
      ${paths.map((d,i)=>`<g class="hero-current-lane" style="--lane-delay:${-i*2.15}s;--lane-duration:${8+i*1.4}s"><path d="${d}" class="hero-current-rail"/><path d="${d}" class="hero-current-packet" pathLength="1000"/></g>`).join('')}
      <g class="hero-field-contours"><ellipse cx="367" cy="215" rx="62" ry="57"/><ellipse cx="367" cy="215" rx="95" ry="87"/><ellipse cx="367" cy="215" rx="129" ry="118"/></g>
      <circle class="hero-field-core" cx="367" cy="215" r="4"/>
      <circle class="hero-field-pulse" cx="367" cy="215" r="24"/>
    </svg>
  </div>`;
}
