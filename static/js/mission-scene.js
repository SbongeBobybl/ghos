/* Original decorative vector artwork. Not a network topology or live telemetry. */
function turbine(x, y, scale = 1, delay = 0) {
  const blade = '<path d="M0 0 C-8-12-6-41 0-57 C5-38 7-15 0 0Z"/>';
  return `<g transform="translate(${x} ${y}) scale(${scale})" class="mission-turbine"><path class="turbine-mast" d="M-3 0 -6 84 6 84 3 0Z"/><ellipse cx="0" cy="87" rx="19" ry="4" class="turbine-foot"/><g class="mission-rotor" style="animation-delay:${delay}s">${blade}<g transform="rotate(120)">${blade}</g><g transform="rotate(240)">${blade}</g></g><circle r="4" fill="#c1f4ed"/></g>`;
}

export function missionScene() {
  const grid = Array.from({ length: 11 }, (_, i) => `<path d="M${90+i*42} ${220+i*8} l-130 145 M${90+i*42} ${220+i*8} l210 -92"/>`).join('');
  const cells = Array.from({ length: 3 }, (_, row) => Array.from({ length: 4 }, (_, col) => `<path d="M${180+col*27-row*12} ${360+row*16} l23 8 -10 12 -23 -8Z"/>`).join('')).join('');
  return `<div class="mission-world" data-mission-tilt>
    <svg class="mission-world-svg" viewBox="0 0 720 550" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="missionLand" x1=".2" y1="0" x2=".8" y2="1"><stop stop-color="#214351"/><stop offset="1" stop-color="#0a1c2e"/></linearGradient>
        <linearGradient id="missionStack" x1="0" x2="1"><stop stop-color="#537c8b"/><stop offset=".5" stop-color="#264c63"/><stop offset="1" stop-color="#102d44"/></linearGradient>
        <linearGradient id="missionPower" x1="0" x2="1"><stop stop-color="#5be0c0"/><stop offset="1" stop-color="#81b5ed"/></linearGradient>
        <radialGradient id="missionHalo"><stop stop-color="#4bbba4" stop-opacity=".2"/><stop offset="1" stop-color="#4bbba4" stop-opacity="0"/></radialGradient>
        <clipPath id="missionGroundClip"><path d="M73 323 303 188 653 326 423 477Z"/></clipPath>
      </defs>
      <ellipse cx="366" cy="327" rx="312" ry="200" fill="url(#missionHalo)"/>
      <g class="mission-orbits" stroke="#60969e" stroke-width=".65"><ellipse cx="365" cy="324" rx="314" ry="159" transform="rotate(-13 365 324)"/><ellipse cx="365" cy="324" rx="278" ry="133" transform="rotate(-13 365 324)" stroke-dasharray="3 9"/></g>
      <g class="mission-ground"><path d="M73 323 303 188 653 326 423 477Z" fill="url(#missionLand)" stroke="#3e6477"/><path d="M73 323v17l350 156v-19 M423 496l230-152v-18" fill="#0a1e30" stroke="#294857"/><g clip-path="url(#missionGroundClip)" stroke="#75a5b3" stroke-width=".6" opacity=".2">${grid}</g></g>
      <g class="mission-conduits" stroke="url(#missionPower)" stroke-width="1.7"><path d="M234 292 359 340 468 286"/><path d="M242 400 359 340 485 395 556 355"/></g>
      <g class="mission-flow" stroke="#a6f5d5" stroke-width="3" stroke-dasharray="5 135"><path d="M234 292 359 340 468 286"/><path d="M242 400 359 340 485 395 556 355"/></g>
      <g class="mission-windfarm">${turbine(178,223,.78,-1)}${turbine(245,205,1.12,-3)}${turbine(296,247,.60,-2)}</g>
      <g class="mission-solar"><path d="M141 400 261 445 302 393 181 352Z" fill="#102e4a" stroke="#6696ba"/><g stroke="#7bb5d7" fill="#22476b" stroke-width=".8">${cells}</g><path class="mission-solar-shine" d="M171 372 282 410" stroke="#ade2eb" stroke-width="3" opacity=".8"/></g>
      <g class="mission-station" stroke="#7ba6bf" stroke-width="1.2"><path d="m353 266-27 75h54Z M337 313h35 M341 300h27 M345 286h20 M353 266v-15 M331 291h44 M324 307h58"/><path d="m342 299 27 14-33 14 37 14" stroke-width=".7"/><circle cx="353" cy="345" r="19" stroke="#63c0ae" stroke-dasharray="2 4"/></g>
      <g class="mission-electrolyzer"><path d="M433 274v-72l76 27v76Z" fill="url(#missionStack)" stroke="#719aa5"/><path d="m433 202 25-15 76 28-25 14Z" fill="#597e8a" stroke="#719aa5"/><path d="M509 229l25-14v73l-25 17Z" fill="#193d53" stroke="#719aa5"/>
        ${[0,1,2,3,4].map(i=>`<path d="m443 ${218+i*10} 55 20" stroke="#82c3c1" opacity=".55"/>`).join('')}
        <path class="mission-cell-current" d="m443 218 55 20" stroke="#b4f4db" stroke-width="3"/>
      </g>
      <g class="mission-storage" stroke="#91abbf">${[0,1,2].map(i=>`<g transform="translate(${522+i*29} ${309-i*11})"><path d="M-10 0v57c0 10 23 10 23 0V0" fill="url(#missionStack)"/><ellipse cx="1.5" rx="11.5" ry="6" fill="#6a94a7"/><path d="M-8 35h19" stroke="#70b4c0"/><path d="M1-6v-9h8"/></g>`).join('')}</g>
      <g class="mission-beacons" fill="#b8f0d4"><circle cx="234" cy="292" r="3"/><circle cx="359" cy="340" r="4"/><circle cx="485" cy="395" r="3"/></g>
      <g class="mission-callouts" stroke="#6b91a4" stroke-width=".7"><path d="M244 167v-35h63 M212 432v45h-75 M491 193v-58h60 M584 350h63"/></g>
      <g fill="#b8cdd9" font-family="Arial, sans-serif" font-size="10" letter-spacing="2"><text x="253" y="123">WIND</text><text x="137" y="494">SOLAR</text><text x="503" y="125">ELECTROLYSIS</text><text x="613" y="340">H₂</text></g>
    </svg>
    <span class="mission-scene-caption">风光 · 配网 · 制氢<span>系统示意</span></span>
  </div>`;
}
