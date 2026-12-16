# Operational Register

Defaults for dashboards, admin consoles, finance, clinical and other work screens where the project leaves the choice open. The product's own system always wins.

## Fallback components

- **Sidebar:** 240 to 260px fixed, solid background, 1px border-right. No floating shell, no rounded outer corners.
- **Cards:** only for repeated items or framed tools. 8 to 12px radius max, 1px border, shadow max `0 2px 8px rgba(0,0,0,0.08)`.
- **Buttons:** solid fill or simple border, 6 to 10px radius. No pills, no gradients.
- **Typography:** one sans family plus optional mono. Body 14 to 16px. No hero-scale type in compact surfaces.
- **Spacing:** 4/8/12/16/24/32px.
- **Borders:** 1px solid, subtle colour.
- **Transitions:** 100 to 200ms ease, opacity or colour only.
- **Inputs:** solid border, labels above the field, simple focus ring.
- **Icons:** 16 to 20px, monochrome, functional, no decorative backgrounds.

## Where character comes from

Match the layout to the work. A comparison benefits from shared columns, a single decision can fit in one narrow flow, and a spatial task may start on a map. Make the key relation easy to see with details like these.

- Tabular figures, right-aligned signed amounts and shared decimal alignment.
- A selected row whose rule extends through the gutter to the detail panel it controls.
- Section numbers hanging into a reserved margin, as on printed stationery.
- Restrained brand colours with distinct, labelled status treatments.

## Patterns

- Content first. Keep a metric only if it informs a decision; no default KPI grid.
- No hero, eyebrow labels, decorative copy or fake charts.
- One title that names the task. Add context only if it changes what the user can do.
- When the detail panel stacks below a long list on mobile, selecting a row moves focus to the detail heading (`tabindex="-1"`) and scrolls it into view, with a visible 44px "Back to selected" control.
- Show the demo or privacy status once, in plain words.

## Proven examples

- **Bank reconciliation:** 8+4 ledger and evidence split, first transaction by y180 desktop / y240 mobile, amounts right-aligned with tabular figures.
- **Clinical intake:** form `grid-column: 1 / 10`, summary `10 / 13`, 9-column section subgrid with title `1 / 4` and fields `4 / 10`; review action aligned to the field column.
