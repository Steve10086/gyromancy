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

Adding ${symbol.gyromancy.fix} enables continuous brewing and fusion. The water ball first follows dedicated water-fusion recipes: drop the required ingredients inside (multiple copies of the same item are supported, with no water bottle needed) and the reaction begins once the area's average elements and any potion already mixed into the sphere meet the recipe's requirements. Otherwise it falls back to standard potion brewing (starting from a water bottle with up to 4 ordinary ingredients, excluding glowstone dust, gunpowder, and dragon's breath, producing only unamplified potions). When the reaction finishes, liquid potion products (ordinary potions, Iron Crystal Potion, Gold Crystal Potion, and Mana-Enriched Solution) blend directly into the water ball itself, while solid products (such as crystal seeds or stone bricks) separate out from the sphere. Removing an ingredient or losing required conditions mid-reaction interrupts it immediately.

Pouring an ordinary potion, Iron Crystal Potion, Gold Crystal Potion, or Mana-Enriched Solution into a water ball blends it straight into the water, tinting the sphere and affecting entities inside. Certain fusion recipes require the water ball to already hold a specific potion mixture.

Adding ${symbol.gyromancy.engaging} drains positive mana across its covered blocks and distributes it evenly as Water. Above 8000 ${unit.gyromancy.gyro} of Water, Water crystals may grow in covered air. Water Ball rejects ${symbol.gyromancy.split}.
