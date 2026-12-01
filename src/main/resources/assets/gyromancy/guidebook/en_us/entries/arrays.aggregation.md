# Aggregation Log

On the third trial, deepslate finally began crystallizing into ore inside the earth field. Earlier notes were hopelessly vague about the drain rune; even more laughable, the old drafts assumed conversion speed climbed linearly forever with Earth concentration. Actual testing proved nothing of the sort. Recorded by Elias.

<!-- page -->

## Structure and Behavior

Center requires exactly one ${symbol.gyromancy.earth} and one ${symbol.gyromancy.drain} (20 ${unit.gyromancy.gyro} of Earth), plus a single Shape sub-structure. Optionally accepts ${symbol.gyromancy.engaging} to continuously drain positive mana across the field and distribute it evenly as Earth. Momentum, arrows, revert runes, and all other inputs are rejected.

Every block inside the field converts independently at once, governed by position and ambient Earth:
- Proximity to the shape's center speeds conversion, running up to three times faster at the center than at the outer edge.
- Higher average Earth concentration accelerates conversion, though the gain tapers off progressively as concentration climbs rather than scaling linearly without limit; at very low concentration, speed holds at a slow minimum floor.

Altering a block mid-conversion or removing its catalyst from the field resets progress at that block immediately.

<!-- page -->

## Conversion Chain and Ore Catalysts

Aggregation supports automatic back-chaining: placing a single higher-tier catalyst inside the field activates every prerequisite step beneath it, turning open air stage by stage into the final ore.

- **Base Strata**: Air condenses into dirt; dirt turns to stone when stone is present; stone turns to deepslate when deepslate is present.
- **Earth Crystal Ore**: Deepslate converts into **Earth Crystal Ore** when an **Earth Crystal Seed** is present.
- **Deepslate Iron Ore**: Deepslate converts into deepslate iron ore when **Iron Crystal** or an **Iron Block** is present.
- **Deepslate Gold Ore**: Deepslate converts into deepslate gold ore when **Gold Crystal** or a **Gold Block** is present (roughly twice as slow as iron ore).
- **Deepslate Diamond Ore**: Deepslate converts into deepslate diamond ore when a **Diamond Crystal Seed** or a **Diamond Block** is present (extremely slow, roughly ten times slower than iron ore).
