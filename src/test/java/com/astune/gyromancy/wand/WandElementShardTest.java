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
}
