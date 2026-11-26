# Direction, Velocity, and Scale

## Basic Composition

Direction and Initial Velocity are the foundational nodes of the Vector Cluster, triggered by ${symbol.gyromancy.arrow} and ${symbol.gyromancy.arrow_up} respectively.

${symbol.gyromancy.arrow} yields a vector along the arrow's facing scaled by its stroke length; ${symbol.gyromancy.arrow_up} yields a vector along the array normal scaled by its stroke length. Both accept additional vector sub-structures inside their ring and sum them together. To a parent array, the whole cluster acts as a single vector input.

Any vector cluster may scale its output with Secret Texts: sum their bitmask and halve it for the scale factor; if ${symbol.gyromancy.secret_text_1} is included, divide by that factor instead of multiplying. Adding ${symbol.gyromancy.revert} flips the output direction. Cassius.
