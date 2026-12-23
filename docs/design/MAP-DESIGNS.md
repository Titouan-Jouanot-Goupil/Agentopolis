# Live City map designs

The City page's map can be drawn in several designs; the **Design** buttons above the
map switch between them, and each browser remembers its choice. Designs
are plug-ins: the city lists every folder it finds in `city/web/static/map-designs/`.

## Add a design in 3 steps

1. Copy `city/web/static/map-designs/_template/` to `map-designs/<slug>/` (slug: lower
   case letters, digits and `-`).
2. Edit `design.json` (`name` on its button, `description` as its tooltip) and
   `design.css`. Scope **every** rule to `.city-scene[data-design="<slug>"]`, or it will
   leak into the other designs (a test checks this).
3. Deploy the city (the list is read when the website starts). No Python or template
   change is needed.

## What a design may set

- The scene's custom properties: `--map-ink` (text and lines), `--map-ground`,
  `--map-building`, `--map-building-edge`, `--map-window`, and the scene's `background`
  and `border-color`.
- The elements: `.project-building`, `.project-windows i`, `.project-queue` (the
  waiting-jobs badge, with `.queue-level-0` to `.queue-level-5`), `.planner-tower`
  (`.active-run` while the planner runs; `.green` `.amber` `.red` `.grey` for its state),
  `.tower-window`, `.tower-spire`, `.city-centre`, `.project-district`, and the worker
  robots' SVG parts (`.robot-head`, `.robot-body`, `.robot-arm`, `.robot-leg`,
  `.robot-antenna-tip`, `.robot-eye`, `.robot-mouth`).
- `:has()` works for state-dependent looks, e.g. lit windows on buildings whose badge is
  not `.queue-level-0` (see `night/design.css`).

## A design with its own markup

When styles are not enough, add `"layout": "<name>"` to `design.json` and the template
`city/web/templates/partials/map_layouts/<name>.html`. It is drawn inside the scene as
`.map-layout.map-layout-<name>`, hidden until a design shows it: the design's CSS hides
`.project-district` and `.city-centre`, and gives its own block a `display`.

- The template gets `m`, from `city/web/maplayout.py`: projects with a letter, workers with a
  number, a state sign and (asleep) the share of the sleep already done, and the positions.
  Compute positions there, never in the template.
- The site's Content-Security-Policy refuses `style="..."`. Use SVG attributes (Orbit) or
  one class per possible position (Isometric).
- Include `map_layouts/legend.html`: it says in words what each letter, number and sign means.
- The map is replaced every 2 seconds. A long animation would start again each time: give it
  `animation-delay: calc(-1 * var(--clock, 0s))`, which `city-map.js` keeps up to date.
- Name keyframes `<slug>-...` (a test checks it).

Keep the animations toggle and `prefers-reduced-motion` working: do not add animations
that ignore `html.animations-off`. No images, fonts or scripts from outside: plain CSS.

## Built-in designs

- `classic`: the base styles in `city.css` (its design.css is empty).
- `night`: Night city: dark sky, moon and stars, lit windows where jobs wait, neon badges.
- `blueprint`: a technical drawing, white lines on a blue grid, monospace labels.
- `clear`: high contrast; worker and planner status shown by outline style (dashed resting, thick solid working, dotted sleeping or error) and a text badge, not by colour.
- `orbit`: a space station (its own markup, SVG). The planner is the star, projects are planets with a moon per waiting job, or a number from 8 on. A sleeping worker's ring fills until its quota resets; a dashed ring is only a next check. A working ship flies to its planet.
- `isometric`: 3D blocks (its own markup, CSS 3D). The more jobs wait, the taller the building; working vehicles drive beside it, the others are parked. Drag, the arrow keys or two buttons turn it by quarter turns.
- `metro`: a transit map (its own markup, SVG). Each project is a coloured, lettered line; its stations are Ready, Running, In review and Accepted, and each open job is a train at the station of its status (a retry stands at Ready; a job waiting for answers has no station). From 5 trains at one station, a number. A running train carries its worker's number and moves only while that worker transmits; a job that has stood more than a day at a station gets a `1d+` sign and an amber outline. Every train, line and station is a link, and a list below says the same in words.
- `deepsea`: Deep sea, the city under water (its own markup, SVG): depth is waiting time. A job floats at the surface and sinks a little each day; four marked levels (today, a few days = 1 to 6, a week = 7 to 13, more = 14 days or longer) and the time written on each job. Projects are coral reefs side by side (12 at most; the list names the others), the planner is the lighthouse. A working worker is a submarine with its lamp on beside its job; the others rest on the sea floor, a sleeping one with the time it wakes (`~` for a next check only), an error with a `!` sign. At most 12 jobs are drawn per reef (the deepest ones), the rest are a number. Bubbles and sway stop with `prefers-reduced-motion` and **Animations off**; light and dark follow the browser. The list below says everything in words.
- `compact`: a low control-room view for phones: short project tiles, the planner as a bar, small robots.
