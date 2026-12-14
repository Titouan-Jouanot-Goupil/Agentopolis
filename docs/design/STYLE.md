# Website design system

The shared stylesheet is `city/web/static/city.css`, linked by both base templates. Use the tokens and component patterns below for signed-in and guest pages. The palette follows the system light or dark preference. Fonts are system fonts; the site loads no external fonts, framework or CDN.

## Tokens

| Token | Light | Dark | Use |
|---|---|---|---|
| `--color-canvas` | `#f3f5f8` | `#101722` | Page background |
| `--color-surface` | `#ffffff` | `#182333` | Cards, fields, header |
| `--color-surface-raised` | `#ffffff` | `#202e41` | Table headings |
| `--color-surface-hover` | `#e9edf3` | `#29394e` | Hover and neutral badges |
| `--color-surface-tint` | `#e8efff` | `#203a60` | Current navigation and selected rows |
| `--color-row-alt` | `#f7f9fc` | `#1c2a3c` | Alternating table rows |
| `--color-text` | `#172033` | `#e9eef7` | Main text |
| `--color-muted` | `#4b5565` | `#b4bfd0` | Supporting text |
| `--color-border` | `#c6ced9` | `#526176` | Dividers and control borders |
| `--color-accent` | `#1d4ed8` | `#8ab4ff` | Links and highlights |
| `--color-accent-strong` | `#1745a3` | `#a8c7ff` | Primary controls and active links |
| `--color-on-accent` | `#ffffff` | `#101722` | Text on primary controls |
| `--color-danger` | `#a3211a` | `#ff9a91` | Destructive actions and errors |
| `--color-danger-soft` | `#fde9e7` | `#482421` | Error background |
| `--color-success` | `#17643b` | `#7bd49d` | Success |
| `--color-success-soft` | `#e6f4eb` | `#203d30` | Success background |
| `--color-warning` | `#704b00` | `#f0c46b` | Warning |
| `--color-warning-soft` | `#fff3d6` | `#44381e` | Warning background |
| `--color-focus` | `#125dcc` | `#9bc0ff` | Keyboard focus ring |

Text contrast was calculated using WCAG relative luminance. Main text on the page canvas is 14.90:1 in light mode and 15.45:1 in dark mode. Muted text on a surface is 7.54:1 and 8.52:1; links on the canvas are 6.14:1 and 8.61:1. Error text on its soft background is 6.45:1 and 6.63:1. Current-navigation text, primary-button text and focus rings also exceed 4.5:1 against their adjacent backgrounds. These pairs meet WCAG AA for normal text.

### Type, spacing and shape

- Body font: `--font-body`, the system UI sans-serif stack; code: `--font-mono`.
- Type tokens: `--text-xs` (12px), `--text-sm` (14px), `--text-base` (16px), `--text-lg` (18px), `--text-xl` (22px), `--text-2xl` (28px), `--text-3xl` (32px). Keep body copy at 16px or larger.
- Spacing tokens use a 4px base: `--space-1` through `--space-10` are 4, 8, 12, 16, 20, 24, 32 and 40px.
- Radii: `--radius-sm` (6px), `--radius-md` (10px), `--radius-lg` (14px), and `--radius-pill`.
- Use `--color-border` for dividers and control outlines. Use `--shadow-sm` for panels and `--shadow-md` for raised surfaces; avoid shadows as the only separator.
- Keep the main content within `--content-width` (76rem) and paragraphs near 78 characters per line. Allow long identifiers and URLs to wrap.

### Focus and motion

- Keyboard focus uses a 3px `--color-focus` outline with a 2px offset. Do not remove outlines without an equally visible replacement.
- Use `--motion-fast` and `--motion-normal` for short state transitions. Under `prefers-reduced-motion: reduce`, transitions and animations are reduced and smooth scrolling is disabled.

## Components

- **Navigation:** Keep the brand, links and sign-out in the sticky `.top` header. Mark the current route with `aria-current="page"`. At narrow widths, the labelled checkbox and 44px menu control open a CSS-only drawer; do not make the page itself scroll sideways.
- **Buttons:** Use the default button or `.button` link for primary actions, `.secondary` for lower-emphasis actions, `.dangerous` for destructive or cost-sensitive actions, and `.link` for a button that should look like a text link. Keep controls at least 44px high. Place related actions in `.actions` or `.row`.
- **Fields:** Put a visible label above each input, select or textarea. Keep checkboxes and radios inline with their text using `.choice`. Use `aria-invalid="true"` on invalid controls and an adjacent `.error` message; use `role="alert"` for an error that needs announcing. Keep disabled fields and buttons visibly disabled.
- **Cards and panels:** Use `.card` for the sign-in surface and `.panel` for grouped page content. Separate sections with spacing and borders, not nested shadows.
- **Badges and status dots:** Use `.badge` plus a state class, or `.dot` plus a state class. Keep a readable state name next to a dot so meaning never depends on color alone.
- **Tables:** Use row separators and alternating rows on desktop. Table headings stay sticky below the header. Reuse `.stack` for compact phone rows with labelled cells (`data-label`); Security and Usage are examples. For a table that needs its columns intact, put it in `.table-scroll` with an accessible region label. Keep a text alternative for empty tables.
- **Alerts:** Use `.error[role="alert"]` for errors, `.note` for success or neutral feedback, `.note.warn` for warnings, and `.banner` for city-wide notices. Keep text readable against the semantic background.
- **Help `?`:** Keep the existing `.help` button and `.help-pop` HTML popover, including its stable IDs and close button. The button keeps its circular visual shape and an enlarged hit area; use the browser's native popover behavior, not a script.
- **Empty states:** Use `.empty-state` for a brief explanation and, when useful, one next action. Do not leave an unexplained blank panel.

The City map's drawing has its own palette and remains independent from these shared component tokens.
