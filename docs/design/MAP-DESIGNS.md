# Live City map designs

The City page's map can be drawn in several designs; the **Design** selector next to the
animations button switches between them, and each browser remembers its choice. Designs
are plug-ins: the city lists every folder it finds in `city/web/static/map-designs/`.

## Add a design in 3 steps

1. Copy `city/web/static/map-designs/_template/` to `map-designs/<slug>/` (slug: lower
   case letters, digits and `-`).
2. Edit `design.json` (`name` shown in the selector, `description` as its tooltip) and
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

Keep the animations toggle and `prefers-reduced-motion` working: do not add animations
that ignore `html.animations-off`. No images, fonts or scripts from outside: plain CSS.

## Built-in designs

- `classic`: the base styles in `city.css` (its design.css is empty).
- `night`: Night city: dark sky, moon and stars, lit windows where jobs wait, neon badges.
- `blueprint`: a technical drawing, white lines on a blue grid, monospace labels.
- `clear`: high contrast; worker and planner status shown by outline style (dashed resting, thick solid working, dotted sleeping or error) and a text badge, not by colour.
- `compact`: a low control-room view for phones: short project tiles, the planner as a bar, small robots.
