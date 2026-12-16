# Banned Patterns

Defaults where the product has no stronger convention. Preserve established branding and required behaviour. Items marked *(operational)* are relaxed in the structured and expressive registers as noted.

## Layout

| Banned | Use instead |
|---|---|
| Floating detached sidebar in a rounded shell | Fixed sidebar, solid background, 1px border-right |
| Marketing hero inside a product surface | One title that names the task |
| Metric-card grid as the default dashboard | Content first; keep metrics that inform a decision |
| Asymmetry with no purpose *(operational: any asymmetry)* | Predictable grid, or one named exception in structured/expressive |
| Several overlapping or rotated elements | Exactly one exception, positioned explicitly |
| Dead space to look expensive; fixed-height regions under short content | Content sets height; consistent 24 to 32px padding |
| `100vh` page shells | Content height |
| Mobile: desktop regions stacked unchanged | Rethink mobile order; measurable first-viewport target |

## Components

| Banned | Use instead |
|---|---|
| Glassmorphism, frosted panels | Solid background, 1px border |
| Cards nested to separate single fields | Spacing or a rule; keep a boundary only for a separate scope |
| Floating cards with dramatic shadows | Max `0 2px 8px rgba(0,0,0,0.08)` |
| Pill buttons everywhere | 6 to 10px radius, or square in poster/hardware cues |
| Gradient buttons | Solid fill or outline |
| One action button per row for the same action | Select the row, act once in a strip |
| Selected option and primary button with the same fill | Distinct treatments |
| Square controls that grow with column width | `aspect-ratio: auto` with a fixed height at that breakpoint |
| Floating or animated input labels | Labels above the field |
| Sliding pill tab indicator | Underline or border |
| Status dots via `::before` | Inline text or badge |

## Typography

| Banned | Use instead |
|---|---|
| Eyebrow label above a heading that already names the section | The heading alone |
| Uppercase tracked labels everywhere | Short categorical labels only, tracking at most `.08em` |
| Essential data under 12px, hairline weights or tracking over `.04em` | 14px data, 12px metadata, weight 500 to 700 |
| Gradient text | Solid colour |
| Mixed serif and sans *(operational)* | One family; structured/expressive may pair one display and one text face |
| Decorative copy ("One place to track what matters") | Direct, functional headings |
| `Segoe UI`, `Trebuchet MS`, `Arial` stacks | System UI or a deliberate family; verify the rendered font |

## Colour and visual

| Banned | Use instead |
|---|---|
| Soft corporate or purple-blue gradients | Solid colours from tokens, palettes or the cue |
| Blue-black "premium dark mode" gradient | True dark surfaces |
| Glows on cards or buttons | None |
| Decorative conic donuts and fake charts | Real data or nothing |
| Gradient borders | 1px solid |
| Random colour combinations | Tokens, `colour-palettes.md`, or three inks from the cue |
| Stock or filler icons | Functional icons only, or an original illustration |

## Motion

| Banned | Use instead |
|---|---|
| Transform on hover | Colour or border change |
| Bounce, spring, scale | 100 to 200ms ease |
| Entrance animations | None, or a simple opacity fade |

## Copy

| Banned | Use instead |
|---|---|
| Middle dots and em dashes as separators | Spacing, a label or a 1px rule |
| The same date, code or count repeated nearby | Show it once |
| Prompt fragments or design notes in the UI | Remove |

## The rule

Compare the result with a neighbouring screen. If a change breaks a familiar pattern, name the user need that justifies it, or keep the pattern.
