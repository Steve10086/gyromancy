# Call a Sphere of Water

If you have ${ink.gyromancy.water_ink} Ink mixed from fish powder, you can sketch a water ball right away. Draw a wide, bold outer circle and place ${symbol.gyromancy.water} inside.

To send it surging forward, pick up ${ink.gyromancy.mana_ink} Ink and add ${symbol.gyromancy.arrow} inside the same circle.

:::image gyromancy:textures/guide/water_basic.png width=60 height=60
:::
<!-- [Caption: An outer circle containing a Water rune and a forward-pointing Arrow rune] -->

When the water ball hits something, it bursts into a splash and shoves whatever stood in its way. If you would rather brew potions with it, add one stroke of ${symbol.gyromancy.fix} inside the ring, toss a water bottle and your herbs into the sphere, and wait for the brew to finish on its own.

:::image gyromancy:textures/guide/water_fix.png width=60 height=60
:::
<!-- [Caption: An outer circle containing a Water rune, an Arrow rune, and a Fix rune] -->

<!-- page -->

Initial size and growth match Fireball, starting at 0.1 meters and staying still until fully grown. Excessive speed, traveling over 128 meters from the array, or touching another water ball dissipates it. In water-rich air it absorbs mana to grow up to 5 meters in diameter; in dry air it shrinks rapidly.

Impact against blocks or creatures removes the water ball and triggers a water burst: entities ahead are shoved back, and air blocks within twice the ball's diameter fill with flowing water. Loose items caught inside orbit the water ball and fall again once they leave its reach.

Adding ${symbol.gyromancy.fix} enables continuous brewing. Starting from a water bottle inside its volume, it draws in up to 4 standard potion ingredients to brew base-level potions, taking longer with more ingredients. Glowstone dust, gunpowder, and dragon's breath are excluded, and only unamplified potions are produced. Removing or losing an ingredient mid-brew cancels the process; finished potions and leftover containers appear above the sphere.

Adding ${symbol.gyromancy.engaging} drains positive mana across its covered blocks and distributes it evenly as Water. Above 8000 ${unit.gyromancy.gyro} of Water, Water crystals may grow in covered air. Water Ball rejects ${symbol.gyromancy.split}.
