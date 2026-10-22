package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class PlacementDirectionPayloadTest {
    @Test
    void payloadWritesTheCurrentArrayNormalToItsOwner() {
        SurfaceFrame frame = new SurfaceFrame(
                Vec3.ZERO, new Vec3(1.0, 0.0, 0.0),
                new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, 1.0));
        RecordingEffect owner = new RecordingEffect(frame);

        new PlacementDirectionPayload().onEntityTick(
                EntityTickContext.of(owner, new HashMap<>()));

        assertEquals(frame.normal(), owner.direction);
    }

    private static final class RecordingEffect implements MagicEffect {
        private final SurfaceFrame frame;
        private Vec3 direction;

        private RecordingEffect(SurfaceFrame frame) {
            this.frame = frame;
        }

        @Override
        public Level level() {
            return null;
        }

        @Override
        public Vec3 position() {
            return Vec3.ZERO;
        }

        @Override
        public AABB bounds() {
            return new AABB(0.0, 0.0, 0.0, 1.0, 1.0, 1.0);
        }

        @Override
        public boolean isAlive() {
            return true;
        }

        @Override
        public void discard() {
        }

        @Override
        public List<BlockPos> listInside() {
            return List.of();
        }

        @Override
        public SurfaceFrame currentArrayFrame() {
            return frame;
        }

        @Override
        public void setEffectDirection(Vec3 direction) {
            this.direction = direction;
        }
    }
}
