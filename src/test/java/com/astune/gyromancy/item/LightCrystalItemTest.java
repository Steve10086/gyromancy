package com.astune.gyromancy.item;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class LightCrystalItemTest {
    @Test
    void fragmentExpiresOnItsFiftiethTick() {
        assertFalse(LightCrystalItem.isFragmentExpired(0));
        assertFalse(LightCrystalItem.isFragmentExpired(
                LightCrystalItem.FRAGMENT_LIFETIME_TICKS - 2));
        assertTrue(LightCrystalItem.isFragmentExpired(
                LightCrystalItem.FRAGMENT_LIFETIME_TICKS - 1));
        assertTrue(LightCrystalItem.isFragmentExpired(
                LightCrystalItem.FRAGMENT_LIFETIME_TICKS));
    }
}
