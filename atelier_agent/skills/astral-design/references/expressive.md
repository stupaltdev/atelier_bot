# Structured and Expressive Registers

For products where personality helps people recognise and use the product. The shared grid, type floors and verification rules still apply.

## Clean, chaotic, organised

| Trait | Mechanics |
|---|---|
| Organised | 12-column grid with explicit lines, 8px rhythm, shared tracks, readable contrast |
| Chaotic | One named exception: crossing a seam, an overhang into a reserved gutter, one rotated tag, an oversized typographic anchor in reserved space |
| Clean | No gradients, floating shadows, rounded card bloat, filler icons or marketing copy |

Chaos is a positioned exception to a predictable system, not a collection of effects.

## Exception catalogue

Pick one. Each worked in testing because it also carried meaning.

| Product | Exception | Job it does |
|---|---|---|
| Botanical storefront | Branch drawing crosses the illustration divider into whitespace | Identifies the exact cultivar |
| Architecture essay | Caption straddles the drawing frame border | Ties annotation to the figure |
| Night train planner | Selected route line crosses the gutter into the fare row | Shows which train the fare belongs to |
| Courier dispatch | Selected-address strip crosses the map edge | Links map selection to the delivery action |
| Drum sequencer | BPM numeral crosses a hardware divider | Makes tempo the dominant reading |
| Festival timetable | Rotated date ticket overlaps an artwork seam | Carries the event dates |
| Recipe | Tilted prep-time label straddles the illustration seam | Answers "how long?" at a glance |

## Whimsy budget

- Expressive register only, and only when the subject isn't clinical, financial or administrative.
- One original, subject-specific illustration or interaction: a hand-inked pancake stack, a sectional drawing with human-scale figures, an op-art poster panel.
- The illustration should explain, identify or navigate. Remove it and check the page still works.
- Never add decorative elements to fill space.

## Type pairing

- One display face that fits the cue (condensed poster type, botanical serif, Swiss grotesk) with one text face.
- Small sans metadata is where models fail: check that it renders at weight 600 or more and 12px or larger, not as a hairline fallback.
- Keep scaled quantities in the quantity cell and nouns in the name cell (`4` | `large eggs, separated`).

## Responsive

- Change the diagram's axis instead of shrinking it: a horizontal railway timeline becomes vertical at 390px.
- Crop illustrations on phones (for example to 136px high) so the task starts in the first viewport.
- Scale rotated elements on phones (`transform: rotate(-6deg) scale(.72)`, `transform-origin: top right`) and reserve their overhang.

## Cue statements that worked

- "Make it a screenprinted gig poster: warm paper, black ink, vermilion; huge left-aligned condensed masthead beside original op-art SVG."
- "Physical cue: vintage botanical plate with an original detailed branching SVG; drawing crosses one vertical hairline into whitespace only."
- "Use a railway diagram AS the navigation."
- "Swiss editorial spread: 12 columns, asymmetric headline and figure, 1px rules, 58 to 68 character measure."
