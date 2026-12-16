# Astral Design Review Checklist

Apply the checks relevant to this surface. Record untested behaviour separately.

## Product fit

- [ ] Primary action and primary information are named, and both appear in the first viewport.
- [ ] The register (operational, structured, expressive) is stated and fits the product.
- [ ] Existing components and recognisable product cues are preserved.
- [ ] The cue is a concrete reference, carried into a second state or screen.
- [ ] Nothing invents decorative metrics, charts, badges or activity.
- [ ] The screen works with real data, long labels, empty and error states.
- [ ] Comparisons use the same data, order, filters, selection, scroll and viewport.

## Structure

- [ ] Grid regions use explicit `grid-column` lines on a 12-column grid.
- [ ] Spacing follows the 8px rhythm.
- [ ] Headers align to their data; actions align to the fields they submit.
- [ ] Cards appear only for repeated items, modals or framed tools.
- [ ] At most one structural exception, with a stated purpose, overlapping no text or controls.
- [ ] Controls have both minimum and maximum dimensions; no square growth at column changes.
- [ ] No dead space from fixed heights or `100vh`.

## Type and colour

- [ ] Body 16px+, data 14px+, metadata 12px+; critical values weight 500 to 700.
- [ ] The rendered font matches the intended family and weight.
- [ ] Palette comes from tokens, `colour-palettes.md` or the cue; contrast checked in every theme.
- [ ] Selected states and primary actions are visually distinct.

## Interaction

- [ ] Main action and a recovery path tried; visible result and state agree.
- [ ] One primary action per selection.
- [ ] Selected, disabled, empty, loading and error states keep stable dimensions.
- [ ] Keyboard, focus and touch work; a vertical swipe on a horizontal control still scrolls.
- [ ] On stacked mobile layouts, selection reaches the detail and there is a way back.
- [ ] Simulated actions are labelled and have no external effects.

## Responsive

- [ ] Screenshots reviewed at 1200 and 390px.
- [ ] Mobile has its own order and meets a measured first-viewport target.
- [ ] Checked at 360, 768 and either side of each added breakpoint.
- [ ] Visible text rectangles are disjoint; no horizontal overflow.

## Clean

- [ ] No hero, eyebrow labels, decorative copy, gradients, glow, heavy shadows, pills or stock icons.
- [ ] No duplicated metadata, repeated counts or prompt fragments.
- [ ] No middle dots or em dashes as separators in new copy.
- [ ] Motion is 100 to 200ms opacity or colour only.

## Verdict

- **PASS**: the task works and applicable checks have evidence.
- **REVISE**: a check fails or a critical interaction is unverified. Name the smallest mechanical change.
- **ESCALATE**: a consequential product decision cannot be resolved from the brief or project.
