# Light a Little Fire

While you still have some ${ink.gyromancy.fire_ink} Ink mixed from charcoal on hand, find a flat patch of ground and give it a try. Draw your outer circle generous and bold, since wispy strokes will not gather enough heat. Then draw ${symbol.gyromancy.fire} inside, and a ball of flame will kindle right in place.

If you want it to fly outward, take ${ink.gyromancy.mana_ink} Ink ground from silver branches and add ${symbol.gyromancy.arrow} inside the same ring.

:::image gyromancy:textures/guide/example.png width=60 height=60
:::
<!-- [Caption: An outer circle containing a Fire rune and a forward-pointing Arrow rune] -->

Do not make the same blunder I did on my first try. I went out to a meadow hoping to roast a cut of raw meat, sent a fireball straight at it, and blew both the meat and the turf sky-high.

An older apprentice walked past, had a good laugh, and told me to add one more stroke of ${symbol.gyromancy.fix} inside the ring. On the next try, the fireball simply snuffed out on hitting stone without scarring the grass, while the raw meat beside it sizzled and cooked through in no time.

:::image gyromancy:textures/guide/fireball_fix.png width=60 height=60
:::
<!-- [Caption: An outer circle containing a Fire rune, an Arrow rune, and a Fix rune] -->

<!-- page -->

A fireball's initial diameter comes from the area enclosed by its outer circle, at least 0.1 meters. On creation it grows steadily from its minimum size to its target diameter, staying motionless until fully formed. Once grown, any arrow or acceleration sends it flying along a gravity arc. Excessive speed or drifting more than 128 meters from the array dissipates it.

In fire-rich air, a fireball absorbs its stored mana and ambient mana to expand, up to a diameter of 5 meters. When ambient Fire is too thin to support its current size, it shrinks rapidly; colder, fire-poor surroundings accelerate the loss.

When two ordinary fireballs collide and one sphere encloses the other's center, they merge instead of shattering. The one with higher average Fire concentration absorbs the other, combining their target volumes; if tied, the larger one remains.

<!-- page -->

Merging past a diameter of 6 meters turns an ordinary fireball into a huge fireball fixed at 6 meters wide. A huge fireball dries water and waterlogged blocks inside it, slowly melts ordinary stone into lava, and dissolves other magic projectiles on contact. While active, it keeps Fire concentration across its covered blocks at no less than 1000 ${unit.gyromancy.gyro}. Upon dissipation, it scatters 5 small explosive fireballs outward.

An ordinary fireball whose initial size already exceeds 6 meters collapses the moment it grows to 6 meters and cannot form a huge fireball.

Adding ${symbol.gyromancy.fix} stops the fireball from exploding; it simply vanishes on impact. While active, it ignites creatures it touches and cooks or smelts items and blocks inside it. Smelting runs at least as fast as a standard furnace, gaining another multiple of speed for every 1000 ${unit.gyromancy.gyro} of ambient Fire. When average Earth concentration in the area is at least 1000 ${unit.gyromancy.gyro}, it can smelt ${item.gyromancy.earth_crystal_powder} into ${item.gyromancy.earth_crystal}; when average Mana concentration is at least 10000 ${unit.gyromancy.gyro}, it can smelt **Mana-Enriched Solution** into a **Mana Crystal**.

Adding ${symbol.gyromancy.engaging} also removes the explosion. Instead, the fireball drains all available mana from the blocks it covers and distributes it evenly back as Fire. Once local Fire rises above 8000 ${unit.gyromancy.gyro}, Fire crystals may grow in the covered air.
