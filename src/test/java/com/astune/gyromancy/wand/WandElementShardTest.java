package com.astune.gyromancy.wand;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.ink.InkRegistry;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;

class WandElementShardTest {
    @Test
    void eachSupportedElementUsesItsExistingCompositeManaId() {
        assertEquals(InkRegistry.WIND_MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.WIND));
        assertEquals(InkRegistry.FIRE_MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.FIRE));
        assertEquals(InkRegistry.WATER_MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.WATER));
        assertEquals(InkRegistry.EARTH_MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.EARTH));
        assertEquals(InkRegistry.LIGHT_MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.LIGHT));
        assertEquals(InkRegistry.DARK_MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.DARK));
    }

    @Test
    void emptyOrNonElementalShardKeepsManaOnlyId() {
        assertEquals(InkRegistry.MANA_INK_ID,
                WandElementShard.manaIdForElement(null));
        assertEquals(InkRegistry.MANA_INK_ID,
                WandElementShard.manaIdForElement(ElementType.MANA));
    }

    @Test
    void tier2ManaWandDoublesManaAndCombinesUpToTwoCrystalElements() {
        int emptyId = WandElementShard.tier2ManaIdForElements(null, null);
        int[] emptyRow = com.astune.gyromancy.element.ManaIdTable.rowFor(emptyId);
        assertEquals(2, emptyRow[ElementType.MANA.ordinal()]);
        assertEquals(0, emptyRow[ElementType.FIRE.ordinal()]);

        int dualId = WandElementShard.tier2ManaIdForElements(ElementType.FIRE, ElementType.WATER);
        int[] dualRow = com.astune.gyromancy.element.ManaIdTable.rowFor(dualId);
        assertEquals(2, dualRow[ElementType.MANA.ordinal()]);
        assertEquals(1, dualRow[ElementType.FIRE.ordinal()]);
        assertEquals(1, dualRow[ElementType.WATER.ordinal()]);

        int stackedId = WandElementShard.tier2ManaIdForElements(ElementType.WIND, ElementType.WIND);
        int[] stackedRow = com.astune.gyromancy.element.ManaIdTable.rowFor(stackedId);
        assertEquals(2, stackedRow[ElementType.MANA.ordinal()]);
        assertEquals(2, stackedRow[ElementType.WIND.ordinal()]);
    }
}
