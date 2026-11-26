# Shape Modifier

## Defining a Field Volume

Shape produces no effect on its own; it defines the spatial volume for static fields such as Wind Field and Aggregation.

Center holds ${symbol.gyromancy.fix}, paired with exactly one geometry selector: ${symbol.gyromancy.split} for a rectangular box, or an empty outer circle (containing no runes or sub-structures) for a sphere or ellipsoid. Including both or neither invalidates the shape.

Dimensions require three separate Secret Text groups for length, width, and height. Each group's bitmask sum converts at 0.25 meters per unit, strictly above zero and at most 16 meters per side. For example, ${symbol.gyromancy.secret_text_1} alone gives 0.25 meters, while ${symbol.gyromancy.secret_text_3} alone gives 1 meter. An ellipsoidal shape with three equal axes forms a true sphere. Recorded by Elias.
