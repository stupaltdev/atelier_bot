# Astral Design Review Checklist

Use applicable checks. Keep evidence for a review, and flag anything unverified.

## Purpose and character

- [ ] The opening delivers the experience or decision the user asked for. Existing product cues and necessary behaviour survive.
- [ ] A new design has a recognisable composition even with the title covered. A change of nouns and colours would require rethinking the layout.
- [ ] The desktop opening, described as one plain layout sentence, is not title-left/art-right, centred title over a picture, or hero → fact strip → cards → CTA.
- [ ] At thumbnail size the eye finds the subject or main task. At reading size the order and grouping are clear.
- [ ] The work is large enough to inspect on a phone. Important details survive the crop.
- [ ] Each section has a distinct purpose. Headings use one style. Captions, controls and responses add information rather than repeating it.
- [ ] Supporting areas give the focal point room. Effects, labels and controls earn their place. No fake claims, filler or prompt fragments.
- [ ] Real data, long labels and meaningful empty and error states fit. Comparisons use equivalent starting conditions.

## Structure, type and colour

- [ ] Related edges align. Headings match data tracks. Overlaps have reserved space clear of text, controls and focus.
- [ ] Text reflows, controls stay usable and content height fits the task.
- [ ] Prose 16px+, compact data 14px+, metadata 12px+. Check actual font weight, fallback and line breaks.
- [ ] Text and controls meet contrast needs in every supported theme. Colour has a consistent role. Selection and action are distinct.

## Interaction

- [ ] Main action and recovery work. Feedback matches the result. Simulations are labelled.
- [ ] Selected, disabled, empty, loading and error states preserve orientation.
- [ ] Keyboard, focus and touch work. A vertical swipe on a horizontal control still scrolls.
- [ ] A phone user can reach detail and return to the selected item.
- [ ] The static frame is complete. Motion serves the experience and respects reduced motion.

## Responsive evidence

- [ ] Rendered at 1200×900 and 390×844. Reviewed images where available and recorded what measurements alone could establish.
- [ ] The phone retains the defining visual or interaction and meets its first-viewport target.
- [ ] Checked additional breakpoints only where tracks, order or visibility actually change.
- [ ] No unintended horizontal scrolling, clipping or text collisions. Investigated any renderer warnings.

## Verdict for reviews

- **PASS** when applicable checks have evidence.
- **REVISE** when a check fails or a critical behaviour is unverified. Name a specific fix or missing check.
- **ESCALATE** when a consequential product decision needs information beyond the brief and project.
