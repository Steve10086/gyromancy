package com.astune.gyromancy.item;

import com.astune.gyromancy.api.canvas.CarvingSupport;
import com.astune.gyromancy.canvas.CanvasDocument;
import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.HashSet;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class Tier1EquipmentTest {

    @Test
    void windBootsAppliesCameraUpThrustAndCapsAtSixteenBlocksPerSecond() {
        // Looking straight ahead -> cameraUp points +Y
        Vec3 upward = WindBootsItem.applyThrust(Vec3.ZERO, new Vec3(0.0, 1.0, 0.0));
        assertEquals(WindBootsItem.THRUST_ACCEL_PER_TICK, upward.y, 1.0E-9);
        assertTrue(upward.y > 0.08, "Upward thrust must exceed gravity (1.5x) for active upward boost");

        // Looking straight down -> cameraUp points horizontally forward (+Z)
        Vec3 forward = WindBootsItem.applyThrust(Vec3.ZERO, new Vec3(0.0, 0.0, 1.0));
        assertEquals(WindBootsItem.THRUST_ACCEL_PER_TICK, forward.z, 1.0E-9);
        assertEquals(0.0, forward.y, 1.0E-9);

        // Linear decay between 16 blocks/s (0.8) and 17 blocks/s (0.85) along thrust direction
        double midSpeed = (16.5 / 20.0);
        Vec3 mid = WindBootsItem.applyThrust(new Vec3(0.0, 0.0, midSpeed), new Vec3(0.0, 0.0, 1.0));
        assertEquals(midSpeed + 0.5 * WindBootsItem.THRUST_ACCEL_PER_TICK, mid.z, 1.0E-9);

        // At or above 17 blocks/s along thrust direction, acceleration drops to 0 without clamping
        Vec3 atCap = new Vec3(0.0, 0.0, WindBootsItem.ZERO_THRUST_SPEED_PER_TICK);
        assertEquals(atCap, WindBootsItem.applyThrust(atCap, new Vec3(0.0, 0.0, 1.0)));

        Vec3 overCap = new Vec3(0.0, 0.0, 1.2);
        assertEquals(overCap, WindBootsItem.applyThrust(overCap, new Vec3(0.0, 0.0, 1.0)));

        // Fast lateral velocity does not block thrust along an orthogonal direction
        Vec3 lateral = new Vec3(1.5, 0.0, 0.0);
        Vec3 boosted = WindBootsItem.applyThrust(lateral, new Vec3(0.0, 1.0, 0.0));
        assertEquals(1.5, boosted.x, 1.0E-9);
        assertEquals(WindBootsItem.THRUST_ACCEL_PER_TICK, boosted.y, 1.0E-9);
    }

    @Test
    void earthPickaxeArea3x3x3CentersOnClickedBlock() {
        BlockPos center = new BlockPos(10, 64, 20);

        List<BlockPos> cube = EarthPickaxeItem.area3x3x3(center);
        assertEquals(27, cube.size());
        assertEquals(27, new HashSet<>(cube).size());
        assertTrue(cube.contains(center));
        for (BlockPos pos : cube) {
            assertTrue(Math.abs(pos.getX() - 10) <= 1);
            assertTrue(Math.abs(pos.getY() - 64) <= 1);
            assertTrue(Math.abs(pos.getZ() - 20) <= 1);
        }
    }

    @Test
    void vanillaEquipmentCarvingCanvasUses64x64Resolution() {
        CanvasDocument blank = CarvingSupport.blankCanvas();
        assertEquals(CarvingSupport.VANILLA_RESOLUTION_SCALE, blank.resolutionScale());
        assertEquals(64 * 64, blank.colors().length);
    }
}
