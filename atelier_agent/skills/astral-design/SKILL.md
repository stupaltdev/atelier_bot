---
name: astral-design
description: "Frontend design, implementation and visual review for websites, apps, tools and other visible interfaces. Give each brief its own composition, art direction and crafted details. Check usability and responsive layouts with render_screenshot."
metadata:
  version: "2.3.0"
  derived-from: "no-slop-ui 0.8.3 (MIT, Leo Stehlik)"
---
# Astral Design

**First decide: is the visitor here to use a product or to look at a story?** A fictional app is still an app. Apply this distinction both when briefing a worker and when building.

## Products and simulations

For a product, use this section instead of the expressive thumbnail exercise. Load the build loop. In the worker brief specify the first decision, what must be visible together on a phone and which interaction deserves the most care. Do not pitch a landing page.

- Start inside the first task. For browsing, open on search and useful choices. At 390×844 show at least two complete comparable choices with their deciding facts and a way to select each. Avoid an intro, splash, promotional banner or oversized visual above them.
- Put the most memorable moment where it makes sense in the sequence. A route belongs when following a journey, a reveal when opening a result. Never preview a later step as decoration above the first one.
- Set a compact, familiar UI type system. Use one clear brand accent, shared alignment and whitespace. Leave ordinary icons unboxed. Keep generous hit areas without drawing a border around every control. Reserve colour and elevation for real distinctions.
- Give each fact one home. Keep the simulation clear where a mistake could matter. No running commentary, repeated disclaimers or jokes on every label. Put wit into the content and the payoff.
- Review the first phone frame: count the choices someone can actually compare and select. If the useful part is below the fold, cut the competing element. Inspect later states separately without leaving a test state as the default.

Use for UI work, including reviews and small edits. Respect the brief, existing product language, accessibility, localization, security and real data. Read adjacent screens and retain what works. On a focused edit, fit the change to its surroundings. Keep planning, tool notes and commentary about the design out of the page.

Load the [build loop](references/build-loop.md) with `load_skill("astral-design", "references/build-loop.md")`. For creative surfaces also load `load_skill("astral-design", "references/expressive.md")`. Use [operational defaults](references/operational.md) for work screens.

## Expressive work only: before writing a new design

1. **Find the hook.** Who is here, what should they see, feel or do first, and what detail belongs specifically to this brief? Look at the actual content and assets. A typeface name, a place and a product can call for very different interpretations. Use context to resolve ambiguity. Background workers make a reasonable choice.
2. **Imagine three thumbnails.** One line each privately. Change the dominant shape, the medium and what the visitor can do. Try one with no introduction at all. A visitor might play the opening bars of a score, change the text of a type specimen or follow a river downstream. Pick the most arresting idea that still works on a phone. Build only the winner.
3. **Reject the interchangeable draft.** Hide the logo and replace the nouns. Could this still be a portfolio, a menu AND a joke page? On an open expressive brief these openings are the template, not a concept: a headline block on the left with artwork on the right, a centred headline over a picture, or hero → fact strip → card grid → CTA band → footer. Saying you avoided them does not count; the first 1200px screenshot decides. Instead make the drawing the entire space, open directly on the collection, set the words inside the subject or build the artefact. Watch for cream paper, tiny uppercase mono eyebrows, arbitrary numbering, cartoon faces on objects and ruled rows travelling together from brief to brief.
4. **Build the smallest complete experience.** A personal site might need one image, a sentence and a response. A shop might open directly on the products. Give the main attraction enough room to inspect it on both screens. Stop when the request is satisfied. Add a section only if it answers a different question or supports a distinct task.

**Website workers, start writing as soon as you pick a direction.** Put code directly into `write_file`, one file per call. Refine it in place with `edit_file`.

## Match the amount of expression to the moment

- **Expressive** — sites, portfolios, stories, events, playful experiments. Be ambitious by default. Let the work, a scene, custom lettering, a reveal or the subject itself organise the page. Give the opening a strong silhouette, then vary density, scale and pace as people explore. Carry the craft all the way to the end.
- **Structured** — shops, planners, creative tools. Make the distinctive visual do work. Show what a choice changes, keep the price or consequence nearby and carry the choice into the next state.
- **Operational** — queues, admin, forms, finance. Lead with the decision and the data. Make the standout feature the ease of finding, comparing or correcting something. Invest in alignment, legibility, meaningful data graphics, selection and recovery. Keep ornament clear of the work.

A shop window can be exuberant and its checkout quiet. Let the user's direction and the current task decide.

## Decide what needs words

- Give each fact one home. If the hours are on the shop sign, skip the paragraph repeating them. Repeat information only when it serves a new purpose, such as confirming an order. A button can stand alone without a coloured label, question and explanation above it.
- Spend creativity on the response. Let the visitor's choice change the work itself. A character might recall a detail from its story; a product preview can show the exact combination going into the order. Skip commentary that merely narrates a click.
- Give each heading one job and one style. Name the content in words a visitor would use, or omit the visible heading if the content already introduces itself. No slogan in two halves, second line in accent italics, highlighted last word or arbitrary colour change. Keep semantic headings for navigation.
- Keep labels for inputs, distinctions people need to make, real status and safety. Delete ornamental captions, invented issue numbers, production notes and descriptions of visible effects, even in a design inspired by print. Put colour in the work itself.

## Give it finish

- **At a distance** use contrast in scale, shape, light, negative space or density to establish a clear focal point. Choose the layout that fits the content, from a single uninterrupted field to precise shared tracks. Align related edges. Reserve space for overlaps and keep text, focus and actions clear.
- **Choose type for this brief.** Pick faces whose shapes say something about the subject, then commit: a condensed grotesque, a wedge serif, a rounded slab, a blackletter accent, hand-set pixel glyphs drawn as SVG. A default UI sans for every element is the most common reason a page looks generated.
- **At reading distance** compose actual words and imagery together. Shape line breaks, weight, measure and spacing. Choose colours from the subject or product. Use as many tones as the material needs, with stable roles for text, surfaces, actions and states. Check contrast against the busiest area. [Palette fallbacks](references/colour-palettes.md) are optional.
- **Up close** give people the “glitter” of intentional details. Pick a physical property, a quirk of the content or an interaction to reward attention. Show how it affects edges, light, texture, transitions or feedback. Repeat with variation. Even a spare page can have extraordinary letterforms or a beautifully resolved change of state.
- **Cut generic filler.** Remove decorative metadata, duplicate labels, fake stats, empty panels, stock icons, repeated card shells and effects anyone could paste on top. Present related facts in plain language. Reserve chips for real filters or choices. Make every control work. Keep copy specific to the people and subject. See [common pitfalls](references/banned-patterns.md).

## Make it work

- Set prose around 16px or larger, 55–70 characters per line for long reading, compact data 14px+, metadata 12px+. Check font fallbacks and long labels. Preserve contrast, semantic headings, keyboard access, visible focus and generous touch targets. Use text as well as colour for status.
- Recompose for 390×844. Keep both the signature and the essential content in reach. Change the crop, order, axis or interaction where needed. Keep meaningful DOM order. Provide touch and keyboard equivalents for hover, a complete still frame and reduced motion.
- Nib website jobs use plain HTML, CSS and JS, relative paths and text files. Start with supplied assets and real content. Choose the medium that suits the work; a strong sequence of images or words may need no illustration. Keep markup, styles and scripts compact and proportional to the brief: write direct, minimal JS rather than bloated state engines, duplicate templates or multi-dozen-kilobyte scripts for small demos. Make the first frame complete without JS. A site may link one or two families from Google Fonts or Bunny Fonts with a close local fallback; screenshots show the fallback. For other stacks follow the project and [stack recipes](references/stack-recipes.md). Existing publishing rules apply.
- **Review before finishing.** Call `render_screenshot` twice in succession, at 1200×900 and 390×844, before refining either layout. Inspect available images and measurements. On an open expressive brief, describe the desktop opening in one plain sentence of layout (such as "big title left, illustration right, button below") and rebuild it if it matches a template from step 3. Keep screenshot review proportional: after the two mandatory captures, run targeted recaptures only to verify fixes for actual defects or a genuinely risky breakpoint, up to two more rounds—do not capture every conceivable viewport or temporary application state. Check the main action and recovery in source. Follow the [review checklist](examples/review-checklist.md) and report only what you verified. Measurements alone cannot establish visual quality or JS behaviour.
