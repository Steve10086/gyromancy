# Crush Log

Center requires both ${symbol.gyromancy.earth} and ${symbol.gyromancy.revert} (20 ${unit.gyromancy.gyro} of Earth), optionally paired with ${symbol.gyromancy.arrow}, ${symbol.gyromancy.arrow_up}, and child effects. Triggers once instantaneously rather than persisting.

Its spherical radius matches the outer circle size, with its center shifted along the array normal according to the arrows. Activation has a strict threshold: every single block inside the sphere must hold at least 100 ${unit.gyromancy.gyro} of Earth, or the array fires without effect. When triggered, intensity scales with average Earth concentration (one tier per 1000 ${unit.gyromancy.gyro}), consuming a hundred times that intensity in Earth from each block.

Shell breaking tier rises closer to the center (tiers 1 through 5 match wood, stone, iron, diamond, and netherite pickaxes). Eligible non-fluid blocks break with normal drops, and creatures inside take magic damage scaling with tier.

Dropped items within the sphere are crushed into products whenever their required tier does not exceed the local shell tier: tier 1 turns cobblestone into gravel, crushes iron and gold ingots into **Iron Powder** and **Gold Powder**, and crushes silver branches, sunflowers, feathers, deepslate, charcoal, and fish into powders; tier 2 and above turn gravel into sand and shatter elemental crystals directly into crystal powders, sparing your mortar. Recorded by Elias.
