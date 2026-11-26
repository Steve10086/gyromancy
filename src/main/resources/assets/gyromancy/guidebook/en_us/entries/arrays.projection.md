# Project an Array Across Space

Sometimes you do not want a spell sitting right under your feet, or you want a drawn pattern to shine in midair ahead of you. That is where projection comes in.

Draw the array you actually want in the middle first. Then take an ink carrying Light (such as ${ink.gyromancy.light_ink} Ink) along with ${ink.gyromancy.mana_ink} Ink, draw a larger outer circle around it, and place ${symbol.gyromancy.star} and ${symbol.gyromancy.split} in the space between.

:::image gyromancy:textures/guide/projection_basic.png width=60 height=60
:::
<!-- [Caption: A large outer circle containing Star, Split, and a nested source circle] -->

Once lit, the inner pattern projects out in front of the array, and the projected image resonates with mana just like real ink. Add an ${symbol.gyromancy.arrow} or two if you want to shift where it lands.

<!-- page -->

The virtual image cast by projection resonates with ambient mana identically to drawn ink. Physical strokes are evidently unnecessary; geometric structure alone drives resonance.

The center requires both ${symbol.gyromancy.star} and ${symbol.gyromancy.split}, enclosing a single source outer circle. Every rune inside that source circle is projected as a whole, excluding the source ring itself. Accepts ${symbol.gyromancy.arrow}, ${symbol.gyromancy.arrow_up}, Secret Texts, and a Placement Emission sub-structure; rejects everything else.

By default the projection offsets nearly 2 meters along the source normal, with arrows and upward arrows adding further displacement. Its elemental supply follows whichever ink type makes up the majority of the source pattern.

Default side length matches the source canvas width (at least 1 meter). Adding Secret Texts overrides this via bitmask sum, with each unit equal to 0.25 meters up to a maximum of 16 meters.

Pairing with Placement Emission and position structures (such as Scatter) releases multiple copies in batches across sampled points fixed for that cast; adding ${symbol.gyromancy.loop} to Placement Emission aligns each copy with the current array normal. Such tidy geometry makes the old superstitions around Light look all the more absurd. Recorded by Celine.
