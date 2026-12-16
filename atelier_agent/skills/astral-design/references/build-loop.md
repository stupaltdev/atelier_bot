# Build loop

## 1. Decide briefly

For an app, trace the shortest path from first choice to outcome. For expressive work compare three compositions. Limit planning to a few lines. For a review or small fix, start with the current design and the requested change. Use the brief to answer these questions as you work.

- Audience, main action or experience, real content that must be visible first.
- What dominates the opening, how the eye moves and what changes next. Which decision makes this unmistakably about this subject?
- Visual medium, type, colour and the detail worth spending time on. For a tool, identify the comparison or state change that deserves that care.
- Desktop arrangement and phone recomposition. Set a measurable target at 390×844, such as the selected route and fare visible together or the first work sample beginning before y600.
- Relevant breakpoints, states and recovery path.

Keep this internal. Build one direction. In a website workspace, call `write_file` for the first file as soon as you pick the direction. Write SVG paths and CSS directly in the tool call. For a review-only request, capture and diagnose within scope.

## 2. Build the decisive part first

- Start with the real content and the most important visual or working control. Give it space in layout. Make the next section or state feel connected. Test the shape of actual words, including a long label.
- Choose intrinsic flow, flex, grid, a scene with its own coordinates or a combination. Align comparable values on shared tracks. Reserve space for art, transforms and sticky controls. Let text reflow and keep touch targets around 44px. Avoid fixed heights that clip content.
- Use local assets and relative paths. Render a complete, meaningful first frame in HTML/CSS/SVG. Keep functional controls and text outside decorative layers. Provide accessible names, hide purely decorative art from assistive technology and keep it from intercepting input.
- Keep the implementation compact and proportional to the brief. Prefer a single straightforward data array, event delegation and concise CSS over verbose boilerplate, repetitive per-item markup or oversized scripts.
- In a worker, read back the ends of long generated files with `read_file` (use `offset` for long files). Remove duplicate or truncated fragments. Check for a second script include, content after `</html>`, unclosed comments and stray closing braces. The static preview can look fine with broken JS.

## 3. Capture proportionally

Start with two mandatory `render_screenshot` captures of the same revision: `width: 1200, height: 900`, then `width: 390, height: 844`. Use `path: "index.html"` in a workspace, `site: "<name>"` for a saved site or inline `html`. Inspect both openings before refining anything. Use `full_page: true` (up to 4000px) only when there is meaningful content below the fold to inspect, and `color_scheme: "dark"` only for supported dark themes. After that, recapture only the specific viewport or state needed to verify a concrete fix or a genuinely risky breakpoint—skip exhaustive sweeps across every screen width and every temporary state file.

The offline Blitz renderer reads local assets under the site subpath. JS never runs and remote fonts and images never load, so a fallback font can change line breaks. It renders gradients (including conic), `clip-path`, `mask-image`, `mix-blend-mode`, `filter: blur()`/`drop-shadow()`, transforms, `box-shadow`, `text-shadow`, `background-clip: text`, local `@font-face` and SVG paths, gradients and patterns. It does **not** render these, even though browsers do:

| Missing in the screenshot | What to do |
|---|---|
| Anything drawn or inserted by JS | Put the artwork and text in markup; let JS enhance it |
| `backdrop-filter`, `-webkit-text-stroke`, `writing-mode`, `float`/`shape-outside`, SVG filter primitives such as `feTurbulence` | Fine as enhancements, but check the fallback still reads; don't build the focal point on them |
| SVG `<text>` without an explicit `font-family` (renders as symbol glyphs) | Always set `font-family` on SVG text, or keep essential words in HTML |
| `<use>` pointing at a symbol in a *different* `<svg>` element | Keep `<defs>` and `<use>` inside the same SVG |
| A tiled SVG or data-URI `background-image` (draws once) | Use a CSS gradient pattern or an SVG `<pattern>` |

Check source before attributing a rendering difference to the live site, and don't "fix" a page that only looks wrong because of a gap in this table.

## 4. Look twice

**First, judge the design.** Inspect both returned images when available. At thumbnail size, where does your eye land? Is the subject or task clear? At full size, look at line endings, edges, detail, contrast and the handoff into the next section. Compare the result to your working note. Check a second state or screen. A technically tidy but interchangeable page needs a design pass.

**Then, check the mechanics.** Read `content_height`, `overflow_x`, collision pairs and landmark coordinates. Compare the target to the actual y-positions. Check visible text, controls and focus clearance. Rotated boxes and clipped artwork can trigger false positives. Investigate against the image and source before changing layout. A measurement error means the check is inconclusive.

If the tool returns **only text**, use the measurements and read the HTML, SVG and CSS. Trace the first visible elements, sizes, breakpoints and state changes. Check whether the intended focal element is present and has space, whether its identifying details exist and whether it survives on phones. Distinguish source estimates from measured landmarks. Report visual appearance as unverified.

## 5. Revise the cause and recapture

Read the whole page as plain text, including below the fold and the responses in scripts. Cut repeated facts, decorative introductions and explanations of obvious actions. Drop entire sections that only retell the opening. Check every heading for split styling and stray coloured labels. Keep useful instructions, accessible names and feedback.

Inspect the edges of the actual work on both screens, even when `overflow_x` is false. Can you see the distinguishing features? If the phone loses them, reframe the image or change the layout. Spend any remaining pass on the strongest idea rather than adding another section.

Keep what works. Fix concrete issues within the brief. For a new design or requested restyle, change composition if the idea is missing. Translate the observation into a specific edit, for example

| Observation | Possible edit |
|---|---|
| First work appears after a full screen of biography | Open with the actual work and place the introduction in its negative space or after it |
| Empty upper half, key content pushed off screen | Remove the forced viewport height and bottom alignment. Fit the main subject and the next useful detail together |
| The subject is an interchangeable blob | Redraw its contour and two identifying interior features from the subject, then crop around those features |
| Every section has the same weight | Give the strongest item a full spread and group secondary material into a compact index |
| Phone loses the main image | Reframe the SVG around the subject with a phone crop and reserve an in-flow caption |
| Lettering loses its first or last glyph on phones | Fit the entire word inside the SVG viewBox with room for stroke widths. Crop the surrounding scenery separately |
| Copy describes the implementation (“no fonts loaded”) | Replace it with a detail about the actual work or remove the line |
| Header and values collide | Put labels and values on the same explicit grid tracks and reset spans at the narrow breakpoint |
| Action disappears below a long list | Bring detail into view on selection, move focus to its heading and offer a return to the selected item |

Compare the same content, filters, selection, scroll position and viewport. Group fixes for both sizes into one pass. Use targeted `edit_file` calls to preserve finished artwork. When a small detail needs adjustment, edit its group or shared style instead of regenerating the document. Recheck both sizes after edits. Stop after three rounds and identify remaining issues.

## 6. Verify and report

Check the main action and recovery, keyboard, touch, focus, reduced motion, long content and relevant selected, disabled, empty, loading and error states. Trace JS in source when execution is unavailable. Label simulated outcomes. Use the [review checklist](../examples/review-checklist.md).

Follow the task's reply format. Keep the result brief, include relevant measurements and distinguish what you saw, measured, read in code or could not check. Never claim to have seen an unavailable image or exercised a JS interaction through a static render.
