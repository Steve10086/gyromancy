# Aggregation Log

On the third trial, deepslate finally began crystallizing into ore inside the earth field. Earlier notes were hopelessly vague about the drain rune; no wonder nothing happened before.

Center requires exactly one ${symbol.gyromancy.earth} and one ${symbol.gyromancy.drain} (20 ${unit.gyromancy.gyro} of Earth), plus a single Shape sub-structure. Optionally accepts ${symbol.gyromancy.engaging} to continuously drain positive mana across the field and distribute it evenly as Earth. Momentum, arrows, revert runes, and all other inputs are rejected.

Every block inside the field converts independently at once. Conversion speed depends on two factors: proximity to the shape's center (center runs three times faster than the outer edge) and average local Earth concentration (scaled against a baseline of 1000 ${unit.gyromancy.gyro}).

Verified conversion chain: air condenses into dirt; dirt turns to stone when stone is present; stone turns to deepslate when deepslate is present; deepslate turns into **Earth Crystal Ore** when an **Earth Crystal Seed** is present. Placing only a higher-tier catalyst (such as an Earth Crystal Seed) inside the field back-chains automatically, driving open air step by step all the way into crystal ore. Altering a block mid-conversion or removing its catalyst resets progress immediately. Recorded by Elias.
