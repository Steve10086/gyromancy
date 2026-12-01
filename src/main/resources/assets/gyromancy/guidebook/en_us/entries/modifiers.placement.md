# Placement Emission and Position Cluster

Since nested outer circles can compose arbitrary vectors, points and directions in space naturally obey an arithmetic of their own. Below I have collected Placement Emission together with the complete rules for position addition, subtraction, uniform spacing, and layered directions, so later practitioners may stop settling for crude single points. Cassius.

<!-- page -->

## Placement Emission

Placement Emission centers on ${symbol.gyromancy.split}. Rather than summoning a projectile of its own, it intercepts an upstream effect and replicates it across multiple positions and directions.

It accepts ${symbol.gyromancy.arrow}, ${symbol.gyromancy.arrow_up}, Position Cluster sub-structures, and optional ${symbol.gyromancy.loop}. Each arrow spawns a copy offset by the circle's radius with initial velocity along that arrow; each position instance spawns a copy at its given point and facing. When neither is present, the upstream effect passes through unchanged.

Adding ${symbol.gyromancy.loop} alters neither count nor position; when paired with Projection, it aligns every projected copy to the current array normal.

<!-- page -->

## Scatter and Spatial Arithmetic

- **Scatter (${symbol.gyromancy.fix})**: Centered on a single ${symbol.gyromancy.fix} with at least one Secret Text rune; the sum of Secret Text values sets the output point count (each additional point adds 10 ${unit.gyromancy.gyro} of Mana cost). Samples randomly inside its volume by default; adding the optional ${symbol.gyromancy.split} switches to an isotropic 3D uniform lattice of evenly spaced points. Optionally accepts ${symbol.gyromancy.revert} to invert directions, plus a Shape and Vector sub-structure in that order (defaulting to a sphere of outer-circle diameter up to 16 meters).
- **Position Add (plain outer circle)**: No center rune. Encloses one or more Position Clusters to merge all their output points; optionally takes up to one Vector Cluster inside ${symbol.gyromancy.outer_circle_1} to shift every resulting point by that offset.
- **Position Subtract (${symbol.gyromancy.eliminate})**: Encloses one or more base Position Clusters in the outer circle, one subtrahend Position Cluster in ${symbol.gyromancy.outer_circle_1}, and optionally one Vector Cluster in ${symbol.gyromancy.outer_circle_2} to shift the subtracted volume. Keeps only points that do not fall inside the subtracted region.

<!-- page -->

## Directional Position Modifiers and Layering

Each directional modifier below wraps one or more child Position Clusters and accepts optional Secret Texts to scale its own directional weight (using the same bitmask scaling as the Vector Cluster, dividing when ${symbol.gyromancy.secret_text_1} is present). Nested directional modifiers sum their weighted vectors directly and normalize to a unit direction upon final emission and flight; wrapping a non-directional source (such as Scatter) overrides its default facing.

- **Contact (${symbol.gyromancy.engaging})**: Assigns each child point the array normal direction; optional ${symbol.gyromancy.revert} inverts it.
- **Toward Origin (${symbol.gyromancy.engaging} + ${symbol.gyromancy.curl})**: Continuously computes the unit direction from each point toward the array origin; optional ${symbol.gyromancy.revert} points away from the origin.
- **Direction Add (${symbol.gyromancy.arrow})**: Encloses one or more Position Clusters in the outer circle and one or more Vector Clusters in ${symbol.gyromancy.outer_circle_1}. Sums the vectors at activation into a constant direction added to inner layers; optional ${symbol.gyromancy.revert} inverts it.
- **Random Direction (${symbol.gyromancy.split})**: Generates an independent uniform random 3D unit direction for each expanded point at activation, persisting with the instance and adding to inner layers.
