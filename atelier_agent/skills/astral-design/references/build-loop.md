# Build Loop

Follow these steps in order. Do not skip the screenshot step. Passing scripted checks does not prove the page looks right: one build passed 48 checks while every column heading was drawn on top of the others.

## Step 1. Fill the spec card

Write this down before coding. Every blank must be concrete. If a blank needs a word like "modern", "clean" or "bold", replace it with something measurable.

```text
Primary action:      [verb + object, e.g. "match a bank line to a ledger entry"]
Primary information: [e.g. "signed amount, date, status"]
Register:            [operational | structured | expressive]
Cue:                 [physical/cultural reference, e.g. "railway timetable diagram"]
Palette:             [project tokens | palette name | 3 inks: paper, ink, accent]
Type:                [display face + text face | one sans + mono]
Grid at 1200:        [region grid-column a/b, region b/c ...]
Exception:           [none | element crosses X into reserved Y; job it does]
Whimsy:              [none | one original SVG of Z]
Mobile target:       [at 390x844: what is fully visible, e.g. "3 rows by y844"]
Breakpoints:         [e.g. <=600px, >=1100px]
States:              [selected, empty, disabled, error, loading ...]
```

## Step 2. Build

- Build to the spec card. Do not add elements that are not on it.
- Write grid spans as `grid-column: start / end`.
- Give every control a min and max size.
- Let content set height. Do not use `100vh`.
- Reserve space for anything rotated, overhanging or sticky.

## Step 3. Capture screenshots

Take both captures after every build or revision using `render_screenshot`, then inspect the returned PNG images carefully:

- Desktop viewport: `render_screenshot` with `width: 1200, height: 900` (and `path: "index.html"` in a workspace, or `site: "<name>"` for a saved site, or inline `html`)
- Mobile viewport: `render_screenshot` with `width: 390, height: 844`
- Optional full-page check: pass `full_page: true` to inspect everything below the fold, and `color_scheme: "dark"` to check dark-mode `@media (prefers-color-scheme: dark)` styles.

`render_screenshot` uses a lightweight static HTML/CSS engine (Blitz: Stylo + Taffy + Parley + vello) with local workspace assets loaded offline and no JavaScript execution. Know its limits before calling something a defect:

- Pages render as if served under `/<site-name>/`, so root-absolute links (`/style.css`) fail exactly like they would live. Fix them to relative paths.
- Remote URLs (Google Fonts, CDN CSS, hotlinked images) never load, and missing font families fall back to Inter. A wrong font here may only mean the font is remote.
- CSS `float` is not laid out (floated boxes render as normal blocks). Use flexbox or grid; don't chase float artifacts.
- Blitz is pre-1.0: close to browsers, not pixel-perfect. Judge layout, spacing, hierarchy and collisions, not sub-pixel differences.
 If a page renders key UI state via JS on load, ensure the static HTML renders meaningful initial content (or inspect a static snapshot) and note what JS-driven interactions were not visually executed. If you cannot capture images, say so in the report. Do not claim visual review you did not do.

## Step 4. Measure

Every `render_screenshot` call automatically computes layout measurements from the rendered box tree and returns them alongside the PNG:

- **Viewport & content height** (`content_height` vs viewport height, so you can spot dead space or buried first-viewport items)
- **Horizontal overflow** (`overflow_x` plus any elements whose right edge exceeds the viewport width; children of an intentional `overflow: hidden` or horizontal scroller also show up here, so confirm in the screenshot)
- **Text collisions** (pairs of non-nested text elements whose middle 60% line boxes overlap; rotated elements can produce false hits because boxes are axis-aligned, so treat each hit as something to verify in the screenshot)
- **Landmark y-positions** (top/bottom `y` coordinates of headers, nav, main, headings and footer so you can verify mobile first-viewport targets like `y844`)

Also check 360px and 768px (or widths on either side of any custom breakpoint) when a layout has non-trivial responsive transitions.

## Step 5. Critique yourself mechanically

Look at each screenshot and write findings as defect -> exact fix. Never write a fix like "improve hierarchy", "tighten", "make it pop" or "more dynamic".

| Seen in screenshot | Exact fix |
|---|---|
| Header labels stacked on top of each other | Scope `grid-area` to row children only, so header cells auto-place in DOM order |
| First item too far down on mobile | At `<=600px`: crop illustration to 136px high, heading band 72px, remove duplicate masthead metadata |
| Small text looks thin or faint | 14px/18px, `font-weight: 600`, `letter-spacing: 0`, full-opacity ink |
| Pads or tiles huge on narrow phones | At that breakpoint: `aspect-ratio: auto; height: 44px; row-gap: 4px` |
| Region widths wrong | Set explicit lines, e.g. `form 1/10; summary 10/13; title 1/4; fields 4/10` |
| Button misaligned with fields | Start the action on the same grid line as the inputs |
| Large empty band under short content | Remove fixed `min-height` on that region; place controls 24px after content |
| Same action repeated on every row | Remove per-row buttons; one action in a selection strip |
| Selected option looks like the buy button | Give selection an outline or tint, keep solid fill for the primary action |
| Rotated or overlapping element covers text | Move it to reserved space, or `scale(.72)` on phones with `transform-origin` set |
| Detail panel far below list on mobile | On select, focus detail heading (`tabindex="-1"`) and scroll to it; add 44px "Back to selected" button |

## Step 6. Revise

- List what worked and must not change.
- Apply only the fixes from step 5.
- Go back to step 3.
- Stop after three rounds. List remaining defects in the report instead of redesigning.

## Step 7. Report

Keep it short and factual:

```text
Built: [file(s)], register, cue.
Verified at 390 and 1200: [measurements, e.g. "first row y547; 3 rows end y815"].
Collisions: none | [list]. Overflow: none | [width].
Interactions tried: [list].
Not tested: [list].
Remaining defects: [list].
```
