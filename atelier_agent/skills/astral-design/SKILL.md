---
name: astral-design
description: "Frontend design, implementation and UI review that avoids generic AI output. Builds operational screens, product pages, editorial layouts and interactive tools from a concrete product cue, a strict grid and measured responsive checks. Use when building, restyling or reviewing a visible interface: dashboards, forms, product pages, editorial pages and interactive tools."
metadata:
  version: "1.0.0"
  derived-from: "no-slop-ui 0.8.3 (MIT, Leo Stehlik)"
---
# Astral Design

Design for the person using the product. Name the decision or action the screen supports, keep what already works, and make every distinctive element do a job.

**Workflow:** follow the [build loop](references/build-loop.md) (`load_skill("astral-design", "references/build-loop.md")`) for every UI task: fill the spec card, build, capture screenshots at 1200 and 390px with `render_screenshot`, inspect the images and layout measurements, fix with exact CSS, repeat at most three rounds, report measurements.

The target is **clean, structured and memorable**: a predictable grid, readable type and familiar controls, with character drawn from the subject rather than added as decoration.

## Activation boundary

Use this skill when the user asks for UI design, frontend implementation, visual polish or design review, when the main deliverable is a visible interface, or when you are the one implementing the interface. Do not use it for backend work, copywriting, diagrams, infrastructure or general code review.

This is a visual-quality layer. Product requirements, accessibility, security, localization, data correctness and an existing design system take precedence. When they conflict with a rule here, keep the requirement and explain the tradeoff.

## 1. Read before designing

1. Look for adjacent screens, tokens, components, interaction patterns and real data. Reuse them; extend a component locally before changing a shared contract.
2. Identify the **primary action** and the **primary information**. Write them down; they decide what the first viewport must contain.
3. Resolve ambiguity from the brief and code. In chat, ask one focused question only when the answer changes the design, for example "Do operators compare many releases or investigate one at a time?" Background workers cannot ask: pick the most reasonable answer and note it in the final message.
4. Keep design reasoning, prompt fragments and review notes out of the interface.

## 2. Choose a register

Pick one register per surface and state it. The register sets how much expression is allowed; the shared rules in sections 3 to 6 apply to all three.

| Register | Use for | Expression budget |
|---|---|---|
| **Operational** | Dashboards, admin, finance, clinical, forms, internal tools | No structural exception by default. Character comes from alignment, type weight and selection geometry. Follow [operational defaults](references/operational.md). |
| **Structured** | Products with a brand but a working task: booking, dispatch, sequencers, checkout | One purposeful exception that also communicates state or selection. |
| **Expressive** | Editorial, storefronts, events, portfolios, cooking, culture | One structural exception plus one original subject-specific illustration or interaction. Follow [expressive system](references/expressive.md). |

An existing design system overrides the register. A restrained finance tool does not become expressive because the user asked for "personality"; give it a sharper grid and better type instead.

## 3. Find the cue

For a new product without a visual system, choose **one concrete physical or cultural reference** from the subject: a botanical plate, a railway diagram, hospital stationery, a screenprinted poster, a hardware panel, a Swiss editorial spread.

- Translate the reference into composition, type, materials and interaction, not stickers on a generic shell.
- The strongest cues have a function: the route line that connects a train to its fare, the section drawing that explains a renovation, the map that is the selection surface.
- Carry the cue into a second state or screen before treating it as a pattern.
- Adjectives ("bold", "dynamic", "premium") are not cues. Replace them with a reference and its mechanics.

## 4. Structure

- **Grid:** a 12-column CSS Grid with explicit `grid-column: start / end` lines. Write spans as grid lines, never as ambiguous ratios like "3 labels, 6 fields, 3 summary".
- **Rhythm:** 8px spacing with 4px subdivisions. No random gaps.
- **Alignment:** repeated values share tracks. Headers align to the data they label. Actions align to the column of the fields they submit.
- **Separation:** 1px solid rules and spacing before containers. Use a card only for a repeated item, a modal or a framed tool with its own scope.
- **Reading measure:** 55 to 70 characters for prose.
- **Dimensions:** give controls a minimum **and** a maximum. `min-height: 44px` alone lets square pads grow to twice the needed height when columns change. Set `aspect-ratio: auto; height: 44px` where the layout changes.
- **Height:** let content set page height. Avoid `100vh`/`min-height: 100vh` shells and fixed-height content regions that leave dead space under short content.

### The exception budget

Structured and expressive registers get **exactly one** structural exception. Name it, give it a purpose and position it explicitly:

- It may cross a gutter, a divider or an image frame.
- It may overlap whitespace, imagery or a structural rule.
- It must never overlap text, controls or focus indicators.
- Reserve space for transformed or overhanging elements in the layout itself; don't rely on luck.
- Rotation is limited to one small element (a tag, ticket or label), between -8deg and 8deg.

## 5. Type, colour and actions

- **Type floors:** content body 16px (17px on phones for long reading), operational data 14px, secondary metadata 12px. Critical quantities, times, prices and action labels use weight 500 to 700. Tracking above `.04em` is for short categorical labels only.
- **Families:** operational uses one sans plus an optional mono. Structured and expressive may pair one display face with one text face when the cue calls for it.
- **Fonts:** verify the font that actually renders. A missing local family falls back silently and changes weight and width.
- **Colour:** follow project tokens first; honour an explicit theme choice before the system preference. Otherwise pick from [palettes](references/colour-palettes.md) or derive three inks from the cue (paper, ink, one accent). Never invent a random combination. Check contrast in every supported theme.
- **Actions:** one primary action per selection. Six rows do not need six "Mark delivered" buttons; select the row, act in one strip.
- **Selection vs action:** a selected option and the primary button must not share the same fill.

## 6. Responsive behaviour

- Design mobile interaction order separately. Do not just stack desktop regions.
- Set a measurable first-viewport target at 390x844, for example "three complete acts by y844" or "price, sizes and purchase action without scrolling".
- When detail stacks far below a list, move focus and scroll to it on selection and offer a visible way back.
- Keep a delivery or purchase action reachable with `position: sticky` when the list is long.
- Test 360, 390, 768 and 1200px, plus one width on each side of every breakpoint you add.

## 7. Clean

Remove before adding. Keep a subtitle, wrapper or count only when removing it loses a distinction, an instruction, an accessible name or a recovery action.

- No marketing hero inside a product surface; no decorative copy.
- No decorative gradients, glassmorphism, glow, gradient text or blurred shadows.
- No repeated rounded card shells, pill buttons everywhere or decorative stock icons.
- No eyebrow label above a heading that already names the section.
- No duplicated metadata: the same date, code or count shown in a masthead and again beside it.
- No middle dots or em dashes as separators in new UI copy; use spacing, a label or a 1px rule.
- Motion: 100 to 200ms opacity or colour changes. No bounce, scale-on-hover or entrance animation.

See [banned patterns](references/banned-patterns.md) for the full list with replacements.

## 8. Verify

Automated checks are not visual review. A build that passed 48 checks still rendered every column heading on top of each other.

1. **Screenshot every round** at 1200px and 390px with `render_screenshot` before judging or revising, then inspect the returned images carefully. If you cannot capture, say so; never claim visual review you did not do.
2. **Measure collisions:** check the overflow and collision report from `render_screenshot` alongside the image; visible text rectangles are pairwise disjoint and headers align to their row tracks. "No horizontal overflow" is not enough.
3. **Exercise the promise:** main action, recovery path, selected, empty, disabled and error states, keyboard and touch. Label simulated outcomes. Since `render_screenshot` renders static HTML/CSS without executing JavaScript, verify JS-driven interactions in code and list interactive states that were not executed visually.
4. **Compare like with like:** same data, order, filters, selection, scroll and viewport. Disclose a deliberate difference.
5. **Report measurements,** not adjectives: "first row at y547", "third act ends y815". List what was not tested.

Use the [review checklist](examples/review-checklist.md). Verdict is **PASS**, **REVISE** with the smallest change named, or **ESCALATE** for an unresolvable product decision.

## 9. Revising your own work

- Before changing anything, list the decisions that worked and keep them.
- Fix only defects you can see in a screenshot or measurement. Write each as defect -> exact CSS (selector, property, value, breakpoint) or a pixel target.
- Do not use vague goals like "improve hierarchy", "make it pop" or "more dynamic". They lead to redesigns, not fixes.
- Do not replace the cue, palette or grid during a revision.
- Stop after three rounds. Report what remains unresolved.

The [build loop](references/build-loop.md) has `render_screenshot` usage, measurement notes and a defect-to-fix table.

## Stack

Prefer the least machinery that preserves the product behaviour. See [stack recipes](references/stack-recipes.md).

- With an existing component system, use it.
- Websites Nib builds are static HTML, CSS and JavaScript with no build step: use CSS custom properties for theming, inline or local SVG for graphics, and no CDN unless necessary. Remote fonts and images do not load in `render_screenshot`, so prefer system font stacks or local font files.
- For a React codebase handed over in a coding job without a component system, **shadcn/ui** with **Sonner** for toasts is a good default. Write the components directly; workers cannot run `npx` or install packages, so list setup commands in the README instead.

## Scope

This skill covers design and visual review within the requested task. It does not change how Nib publishes: website tools and website jobs still publish automatically as their own rules say.
