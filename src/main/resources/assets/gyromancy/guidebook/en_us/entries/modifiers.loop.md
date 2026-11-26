# Loop Modifier

## Repeated Casting

Loop centers on ${symbol.gyromancy.loop}, repeatedly casting a single persistent child effect. The circle must enclose exactly one persistent child (projectiles, fields, Projection, or Wireless) and rejects all other direct runes. Missing, duplicate, or non-persistent children cause the array to fail.

The pause between casts depends on the size difference between the Loop circle and its child circle: closely matched circles fire rapidly, while a Loop circle much larger than its child stretches the interval out.

Maximum simultaneous copies depend on elemental surplus: divide the array's available elements by the child's single-cast requirement, take the smallest ratio across all needed elements, and double it (minimum 1). Casting pauses at the cap until an older copy expires. Breaking the Loop array immediately dissipates every active copy it spawned.

Note that this Loop modifier is distinct from the ${symbol.gyromancy.loop} rune placed inside Placement Emission. Cassius.
