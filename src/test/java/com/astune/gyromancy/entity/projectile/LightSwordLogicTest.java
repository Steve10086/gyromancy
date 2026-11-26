package com.astune.gyromancy.entity.projectile;

import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class LightSwordLogicTest {
    @Test
    void logarithmicDamageNeverFallsBelowBaseDamage() {
        for (float size : new float[]{0.1F, 1.0F, 2.0F}) assertEquals(2.0F, LightSwordLogic.damage(size));
        assertEquals(4.0F, LightSwordLogic.damage((float) Math.exp(2)), 1E-6F);
        assertEquals(6.0F, LightSwordLogic.damage((float) Math.exp(3)), 1E-6F);
    }

    @Test
    void concentrationControlsDropChanceAndCapsAtCertainty() {
        assertEquals(0.01, LightSwordLogic.fragmentChance(-1000), 1E-12);
        assertEquals(0.01, LightSwordLogic.fragmentChance(0), 1E-12);
        assertEquals(0.055, LightSwordLogic.fragmentChance(500), 1E-12);
        assertEquals(0.10, LightSwordLogic.fragmentChance(1000), 1E-12);
        assertEquals(1.0, LightSwordLogic.fragmentChance(Long.MAX_VALUE), 1E-12);
    }

    @Test
    void accumulatedHitsBreakLowerResistanceBlocksFirst() {
        double total = 0;
        for (int hit = 1; hit <= 30; hit++) {
            total += LightSwordLogic.damage(1);
            double dirt = LightSwordLogic.breakProgress(total, 0.5F);
            double stone = LightSwordLogic.breakProgress(total, 6F);
            assertTrue(dirt >= stone);
            if (hit == 2) assertTrue(dirt < 1);
            if (hit == 3) assertEquals(1, dirt);
            if (hit == 29) assertTrue(stone < 1);
            if (hit == 30) assertEquals(1, stone);
        }
        assertEquals(1, LightSwordLogic.breakProgress(2, 0));
        assertEquals(0, LightSwordLogic.breakProgress(total, Float.POSITIVE_INFINITY));
    }

    @Test
    void facingAlwaysProducesFixedSpeedMotion() {
        for (Vec3 facing : new Vec3[]{new Vec3(5, -2, 9), new Vec3(0, 1, 0),
                Vec3.ZERO, new Vec3(Double.NaN, 0, 0)}) {
            assertEquals(LightSwordLogic.SPEED,
                    LightSwordLogic.direction(facing).scale(LightSwordLogic.SPEED).length(), 1E-12);
        }
    }

    @Test
    void attachmentFollowsPlayerBodyWithoutChangingTheLocalHitPoint() {
        Vec3 offset = new Vec3(0.3, 1.4, -0.2);
        Vec3 local = LightSwordLogic.toPlayerFrame(offset, 37);
        assertTrue(offset.distanceTo(LightSwordLogic.fromPlayerFrame(local, 37)) < 1E-6);
        Vec3 rotated = LightSwordLogic.fromPlayerFrame(local, 127);
        assertEquals(offset.y, rotated.y, 1E-6);
        assertEquals(offset.length(), rotated.length(), 1E-6);
        assertTrue(offset.distanceTo(rotated) > 0.1);
    }
}