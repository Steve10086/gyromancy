# A Complete Guide to Simple Arrays

## ${symbol.gyromancy.fire}

Fireball: with ${symbol.gyromancy.fire} as its only rune, the array creates a fireball that explodes on contact and continuously consumes mana from the air.

- Variants:
  - Stabilized: add ${symbol.gyromancy.fix} as the sole modifier. The fireball no longer explodes and can be used for smelting and cooking. It is still extremely hot.

<!-- page -->

## ${symbol.gyromancy.water}

Water Orb: with ${symbol.gyromancy.water} as its only rune, the array creates an orb of water that can carry items and dissolve potions. It bursts on impact and continuously consumes mana from the air.

- Variants:
  - Stabilized: add ${symbol.gyromancy.fix} as the sole modifier. The orb no longer bursts and can be used for brewing.

<!-- page -->

## ${symbol.gyromancy.star}

Illumination: with ${symbol.gyromancy.star} as its only rune, the array creates a ball of light that follows automatically.

Projection: use ${symbol.gyromancy.star} + ${symbol.gyromancy.split} to project the remaining structure. Its distance depends on the arrows, and its size matches the array by default. **The projection can resonate with mana.**

- Variants:
  - Multiple projections: when the remaining structure contains a position provider (such as a spacing group), every valid position projects its own copy. The sampled positions are fixed for that placement. The positions decide where each copy sits, and the arrows only add extra offsets.
  - Size: stack secret-text runes to set the projection's side length as a binary number: each secret text supplies one bit, and the size is that value times 0.25 blocks, capped at 16 blocks.

<!-- page -->

## ${symbol.gyromancy.mana}

Mana Bolt: with ${symbol.gyromancy.mana} as its only rune, the array creates a bolt of mana that draws in the mana around it.

<!-- page -->

## Light Sword

Draw ${symbol.gyromancy.star} and ${symbol.gyromancy.motion} inside the same circle to instantly summon a sword facing out of the array. Extra runes and nested structures are not accepted.

The sword is half the source array's size. It flies straight at one block per tick without gravity and lasts 100 ticks in total.

Base damage is 2. When the natural logarithm of its size exceeds 1, that value multiplies its damage.

<!-- page -->

## Light Sword Impacts

A sword stays on the surface of a player or block it hits and disappears after hitting other entities. Repeated hits accumulate block damage. Lower blast resistance means faster destruction, and destroyed blocks drop nothing.

A sword expiring on an intact block has a 1% base chance to produce a ${item.gyromancy.light_crystal}. Local light concentration increases this chance linearly: 1000 light gives 10%, capped at 100%.

No crystal is produced after hitting other creatures, expiring in flight or on a player, or losing its supporting block.
