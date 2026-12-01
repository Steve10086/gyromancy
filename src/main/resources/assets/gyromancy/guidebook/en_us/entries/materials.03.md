# Metal Powders, Crystal Potions, Mana Crystals, and Infused Bricks

Who would have thought grinding metal ingots and simmering them inside a water ball could yield potions no blacksmith ever dreamed of, and even lead straight to high-tier Mana Crystals? I grouped this whole chain of materials and infused blocks into a single chapter so we do not have to hunt across half the book every time a new recipe turns up. (Mel)

<!-- page -->

## Metal Powders and Crystal Potions

Iron and gold ingots grind into **Iron Powder** and **Gold Powder** in a ${item.gyromancy.mortar}, or shatter straight into powder under a tier 1 Crush array.

:::recipe gyromancy:iron_powder
:::

:::recipe gyromancy:gold_powder
:::

Drop the following combinations into a Water Ball modified with ${symbol.gyromancy.fix} to trigger water fusion (once the reaction finishes, liquid potions blend directly into the water ball while solid products separate out):

- **Iron Crystal Potion**: **Iron Powder** + ${item.gyromancy.earth_crystal_powder}. Drinking grants roughly 80 seconds of **Iron Skin** (boosting armor and attack damage).
- **Gold Crystal Potion**: **Gold Powder** + ${item.gyromancy.earth_crystal_powder}. Drinking restores health immediately and grants roughly 80 seconds of **Shiny**, absorption, and hunger.
- **Diamond Crystal Seed**: **Diamond** + ${item.gyromancy.earth_crystal_powder}. Place directly as a catalyst for diamond ore in Aggregation; ordinary mining yields a diamond, while Silk Touch recovers the seed itself.

<!-- page -->

## Iron Crystal and Gold Crystal

Right-click deepslate while holding an **Iron Crystal Potion** or **Gold Crystal Potion** to turn it straight into **Iron Crystal** or **Gold Crystal**, or craft the potion with deepslate directly.

:::recipe gyromancy:iron_crystal
:::

:::recipe gyromancy:gold_crystal
:::

Place **Iron Crystal** or **Gold Crystal** inside an Aggregation field to catalyze deepslate iron ore or deepslate gold ore. Ordinary mining yields only deepslate; Silk Touch is required to recover the crystal block intact.

<!-- page -->

## Mana-Enriched Solution, Manaification, and Mana Crystal

- **Mana-Enriched Solution**: In an area holding at least **10000 ${unit.gyromancy.gyro}** of Mana, drop one each of Fire, Water, Wind, and Earth crystal powder into a Water Ball with ${symbol.gyromancy.fix} (blending directly into the sphere once complete); alternatively, fuse 3 **Mana Crystal Shards** inside a Water Ball.
- **Manaification and Mana Crystal Block**: Drinking or touching a water ball blended with Mana-Enriched Solution triggers a fatal **Manaification** reaction after 2 seconds, dealing lethal magic damage and condensing a glowing **Mana Crystal Block** on the spot. Mining it drops 2 to 4 **Mana Crystal Shards** (Silk Touch recovers the block).
- **Mana Crystal**: In an area holding at least **10000 ${unit.gyromancy.gyro}** of Mana, smelt **Mana-Enriched Solution** inside a Fireball with ${symbol.gyromancy.fix} to form a whole **Mana Crystal**, the core material for Element Resonance Glasses and the Mana Wand.

<!-- page -->

## Mana-Infused and Redstone Mana-Infused Stone Bricks

- **Mana-Infused Stone Bricks**: Drop ordinary stone bricks into a Water Ball already blended with **Mana-Enriched Solution** (this does not use up the solution in the sphere). Accepts ink and spell arrays normally; mining preserves its ink and mana layer, identical or blank bricks stack cleanly, and placing rotates faces to match your facing. Crafting a brick alone washes it clean.
- **Redstone Mana-Infused Stone Bricks**: Crafted from Mana-Infused Stone Bricks and redstone dust. Keeps every property of infused bricks and automatically emits a full **strength 15 redstone signal** whenever an array using its surface runes is active, dropping back to zero once the array stops. Also washes clean when crafted alone.

:::recipe gyromancy:redstone_mana_infused_stone_bricks
:::
