# Placement Emission and Position Modifiers

## Placement Emission

Placement Emission centers on ${symbol.gyromancy.split}. Rather than summoning a projectile of its own, it intercepts an upstream effect and replicates it across multiple positions and directions.

It accepts ${symbol.gyromancy.arrow}, ${symbol.gyromancy.arrow_up}, position modifiers (Scatter, Contact), and optional ${symbol.gyromancy.loop}. Each arrow spawns a copy offset by the circle's radius with initial velocity along that arrow; each position instance spawns a copy at its given point and facing. When neither is present, the upstream effect passes through unchanged.

Adding ${symbol.gyromancy.loop} alters neither count nor position; when paired with Projection, it aligns every projected copy to the current array normal.

<!-- page -->

## Scatter

Scatter is a position modifier centered on a single ${symbol.gyromancy.fix}, sampling random points across a region for Placement Emission to use.

At least one Secret Text rune is required, and the sum of their values sets the sample count (each additional point raises casting cost by 10 ${unit.gyromancy.gyro} of Mana). Optionally accepts ${symbol.gyromancy.revert} to invert all sample directions, plus a Shape sub-structure and a Vector sub-structure in that order (Shape first, Vector second). The Vector shifts and orients the region center while the Shape bounds it; by default, sampling covers a sphere matching the outer circle's diameter (up to 16 meters).

<!-- page -->

## Contact

Contact is a position modifier centered on a single ${symbol.gyromancy.engaging}, wrapping at least one inner position modifier (such as Scatter or another Contact) and optionally ${symbol.gyromancy.revert} to invert direction.

It converts every inner point into an oriented point aligned along the array normal before handing it to Placement Emission. Cassius.
