# Art direction for expressive and structured work

Start with a verb from the experience. What would a person do with the real thing? Unfold, tune, compare, follow, cut, collect, listen, peek. Let that action suggest how content occupies space. A quiet, typographic composition can be as daring as an illustrated world.

## Invent the layout

Imagine a solid black shape for the most important thing. Where is it, how big is it, what touches it and where does the eye go next? Change the answers across your three thumbnails. These are independent choices to explore, never a preset menu.

- **Spatial logic.** A continuous scene with a clearing for words, a tightly cropped object that runs off an edge, a field of tiny objects with one expanded, a sequence of frames with a sudden close-up, a single line of type that becomes the navigation. Let the actual content suggest another geometry.
- **Visual medium.** Documentary imagery from supplied material, painted light and shadow, type cut from a solid, a working instrument, a precise drawing, a deliberately crude doodle, a live example of the product. Pick a medium you can execute convincingly with available assets.
- **Pace.** Immediate immersion, a joke with a delayed punchline, brisk comparison, slow reading with occasional interruptions, or a compact tool that changes in place. Plan the second view too. A stack of identical title, paragraph and image sections flattens the story.

**Discard the safe first idea on an open brief.** A text column beside an illustration followed by the actual content is a common trap, even with spectacular artwork. Unless requested, eliminate that candidate. Let visitors encounter the thing they came for in the opening composition. For a collection, arrange the pieces themselves into a striking shape, associate the names with the pieces and let people explore from there. For a story, make the first scene do the work of the introduction. For a single object, let its contours determine where the words go. Ask what would break if you removed the subject. If only an empty box remains, push the composition further.

### Let the page become an artefact

The quickest way past the template is to stop designing "a website about X" and build a thing from X's world at screen scale. A bakery becomes its handwritten price board, a band its tour poster and setlist, a plant shop its seed packets, a radio show its cassette J-card, a club night its wristband and door list. The artefact supplies layout (where a label sits, where a fold falls), material (paper, enamel, tape, ink registration), type (stencil, stamped numbers, hand lettering) and an interaction (tear, stamp, flip, fill in). Keep it usable: real HTML text, a clear main action, and a phone version that crops in to the most characterful part of the artefact rather than shrinking the whole thing.

### Same subject, different visual worlds

Consider a site about tidal pools. Three briefs could produce entirely different pages.

- **For children exploring a shore**, look straight down into a rock pool. Cluster creatures around a bright opening in the water. A tap reveals the animal's name and brings its markings into close-up. On a phone, bring the pool closer and move the names into a reachable list linked to the same creatures.
- **For a poet**, set a single verse in a narrow column surrounded by inky space. Let the changing indent of successive lines trace the retreat of water. The last line leaves just a glint of silver at the margin. Preserve the poem's actual words and breaks.
- **For field observers**, put the next safe observation window and site selector on a common time axis. Keep the selected time visible as the observer moves between stations. Use verified tide data and accessible text values.

Borrow the reasoning. Invent imagery from the requested subject. If building a portfolio, show a piece of the person's work at compelling scale right away. If no work was supplied, make an honest original study from the brief or let the typography itself perform. Never invent client credits, testimonials or project results.

## Spend the detail where it will be seen

A memorable composition should survive a squint. Then reward a second look. Work from large to small and finish the chosen medium.

- **Illustration.** Draw a recognisable contour with specific proportions and irregularities. Add interior structure, overlaps, contact shadows and a few sharp highlights consistent with a single light source. For example, a cut citrus fruit needs a thick rind, unequal translucent segments, a fibrous centre and tiny juice vesicles that follow each segment. A labelled circle reads as a placeholder. Build it in layers: base silhouette, a shadow shape in a darker related hue, one or two highlight shapes from the same light source, line work for interior detail, then texture via a `<pattern>` clipped to the form. Five layers is a floor for a focal illustration, not a target. Use SVG `viewBox`, grouped paths, `clipPath` for local texture and `defs`/`use` inside the same SVG for varied repeats. Give each SVG unique IDs. Keep essential labels in HTML.
- **Type as image.** Compose a real word or phrase. Fit the line lengths to a shape, vary weight or width with intent, cut a custom ligature or let a descender guide the eye to the work. Use fluid sizes with `clamp()` and explicit breaks only where they hold on small screens. Keep a semantic, readable version. Avoid relying on an unavailable font.
- **Colour and material.** Decide where the light comes from and which surface catches it. Try rich adjacent hues, a luminous colour field with a dark cutout, bleached highlights against deep shadows, or a nearly monochrome relief. Local gradients, reflection, grain, transparency and glow can describe a material. Concentrate them at the focal point and leave quiet areas. Keep text on reliable contrast.
- **Motion and response.** Let a selection, scroll position or gesture change something meaningful. A print preview might register its separate ink layers as a colour is selected. Align the resting and active frames, make the end state useful, and give immediate keyboard and touch feedback. Use CSS transitions or small JS enhancements. Respect `prefers-reduced-motion` and keep content visible without animation.
- **Continuity.** Echo a visual decision in another scale or state. The irregular cut of a ticket could shape both the opening artwork and the chosen seat in the seating plan. Change its role as the visitor proceeds. Finish prompts, empty states and endings with the same care.

## Test the idea against the page

Would a screenshot still be worth keeping if all effects stopped? Can the viewer recognise the subject without a caption? Does the phone retain the best part? If the most interesting thing is a tiny illustration in a box, try changing the silhouette of the entire section around it. If everything shouts, quiet the surroundings. If the layout works and the art looks schematic, refine the actual contours, lettering or material before adding more UI.
