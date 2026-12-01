# Projection Wand and Mana Wand

## Light-Projecting Implement

The wand went through more revisions than I care to count before settling into today's light-projecting design. Do not ask what happened to the earlier prototypes that took people's fingers off.

:::showcase gyromancy:wand width=80 height=32 scale=0.8
:::

<!-- page -->

## How It Works

The wand holds two projection planes, near (1 meter ahead) and far (1.5 meters ahead), with space for up to **2 canvases** on each plane so different sizes can layer together cleanly.

Use `Shift + right-click` to load canvases and elemental crystals inside. Hold ordinary right-click to project the loaded arrays ahead of you; release to dismiss them. Only valid, resonating arrays will project.

A first-generation wand holds **1 elemental crystal**, supplying both Mana and that crystal's element in equal measure scaled to the canvas area.

<!-- page -->

## First-Generation Wand Blueprint

Assembling a wand requires **4 carved copper rings** (2 of each pattern below):

- First pattern: an outer circle enclosing ${symbol.gyromancy.split}, ${symbol.gyromancy.star}, two ${symbol.gyromancy.arrow}, and ${symbol.gyromancy.cross}.
- Second pattern: an outer circle enclosing ${symbol.gyromancy.drain}, ${symbol.gyromancy.mana}, ${symbol.gyromancy.arrow_up}, and ${symbol.gyromancy.cross}.

:::recipe gyromancy:wand
:::

<!-- page -->

## Mana Wand (Second Generation)

Building on the first-generation blueprint, replace the glass panes with **Mana Crystals** and the stick with ${item.gyromancy.silver_branch}, keeping the exact same carved copper rings, to craft a higher-tier **Mana Wand**.

The Mana Wand doubles projected Mana output and holds up to **2 elemental crystals** at once, allowing either dual-element supply from two different crystals or doubled supply from two of the same element. V.

:::recipe gyromancy:mana_wand
:::
