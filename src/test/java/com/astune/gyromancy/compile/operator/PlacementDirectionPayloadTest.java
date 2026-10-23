package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.effect.MagicEffect;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.compile.position.PositionContext;
import com.astune.gyromancy.compile.position.PositionOp;
import com.astune.gyromancy.compile.position.PositionValue;
import com.astune.gyromancy.compile.position.SpacingOp;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertNull;

class PlacementDirectionPayloadTest {
    @Test
    void payloadAppliesItsOwnPositionChainOnce() {
        RecordingEffect owner = new RecordingEffect(frame(Vec3.ZERO), Vec3.ZERO);
        PositionValue pose = new PositionValue(
                new Vec3(5.0, 6.0, 7.0), new Vec3(0.0, 1.0, 0.0));
        PlacementDirectionPayload payload = new PlacementDirectionPayload(
                new FixedPositionOp(pose));

        payload.onEntityTick(EntityTickContext.of(owner, new HashMap<>()));
        assertEquals(pose.position(), owner.position);
        assertEquals(pose.direction(), owner.direction);

        owner.position = new Vec3(9.0, 9.0, 9.0);
        owner.frame = frame(new Vec3(20.0, 0.0, 0.0));
        payload.onEntityTick(EntityTickContext.of(owner, new HashMap<>()));
        assertEquals(new Vec3(9.0, 9.0, 9.0), owner.position);
        assertEquals(pose.direction(), owner.direction);
    }

    @Test
    void independentPayloadsDoNotShareMoves() {
        RecordingEffect first = new RecordingEffect(frame(Vec3.ZERO), Vec3.ZERO);
        RecordingEffect second = new RecordingEffect(frame(Vec3.ZERO), Vec3.ZERO);
        PositionValue firstPose = new PositionValue(
                new Vec3(1.0, 0.0, 0.0), new Vec3(0.0, 0.0, 1.0));
        PositionValue secondPose = new PositionValue(
                new Vec3(-1.0, 0.0, 0.0), new Vec3(0.0, 0.0, -1.0));

        new PlacementDirectionPayload(new FixedPositionOp(firstPose))
                .onEntityTick(EntityTickContext.of(first, new HashMap<>()));
        new PlacementDirectionPayload(new FixedPositionOp(secondPose))
                .onEntityTick(EntityTickContext.of(second, new HashMap<>()));

        assertEquals(firstPose.position(), first.position);
        assertEquals(secondPose.position(), second.position);
        assertEquals(firstPose.direction(), first.direction);
        assertEquals(secondPose.direction(), second.direction);
    }

    @Test
    void legacyPayloadWithoutAChainDoesNothing() {
        PlacementDirectionPayload loaded = assertInstanceOf(PlacementDirectionPayload.class,
                EntityPayload.loadPayload(new PlacementDirectionPayload().savePayload())
                        .orElseThrow());
        RecordingEffect owner = new RecordingEffect(frame(Vec3.ZERO),
                new Vec3(4.0, 5.0, 6.0));

        loaded.onEntityTick(EntityTickContext.of(owner, new HashMap<>()));

        assertEquals(new Vec3(4.0, 5.0, 6.0), owner.position);
        assertNull(owner.direction);
    }

    @Test
    void payloadCodecRoundTripsItsOwnPositionChain() {
        PositionValue fixed = new PositionValue(
                new Vec3(2.0, 3.0, 4.0), new Vec3(0.0, 1.0, 0.0));
        PlacementDirectionPayload payload = new PlacementDirectionPayload(
                SpacingOp.fixed(fixed));

        PlacementDirectionPayload loaded = assertInstanceOf(PlacementDirectionPayload.class,
                EntityPayload.loadPayload(payload.savePayload()).orElseThrow());
        RecordingEffect owner = new RecordingEffect(frame(Vec3.ZERO), Vec3.ZERO);

        loaded.onEntityTick(EntityTickContext.of(owner, new HashMap<>()));

        assertEquals(fixed.position(), owner.position);
        assertEquals(fixed.direction(), owner.direction);
    }

    private static SurfaceFrame frame(Vec3 origin) {
        return new SurfaceFrame(origin, new Vec3(1.0, 0.0, 0.0),
                new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, 1.0));
    }

    private static final class FixedPositionOp extends PositionOp {
        private final PositionValue value;
        private boolean provided;

        private FixedPositionOp(PositionValue value) {
            super(ResourceLocation.fromNamespaceAndPath("gyromancy", "test_position"),
                    null, List.of(), 0);
            this.value = value;
        }

        @Override
        protected Optional<PositionValue> providePosition(PositionContext context) {
            if (provided) return Optional.empty();
            provided = true;
            return Optional.of(value);
        }
    }

    private static final class RecordingEffect implements MagicEffect {
        private SurfaceFrame frame;
        private Vec3 position;
        private Vec3 direction;

        private RecordingEffect(SurfaceFrame frame, Vec3 position) {
            this.frame = frame;
            this.position = position;
        }

        @Override
        public Level level() {
            return null;
        }

        @Override
        public Vec3 position() {
            return position;
        }

        @Override
        public AABB bounds() {
            return AABB.ofSize(position, 1.0, 1.0, 1.0);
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
        public void setPos(double x, double y, double z) {
            position = new Vec3(x, y, z);
        }

        @Override
        public void setEffectDirection(Vec3 direction) {
            this.direction = direction;
        }
    }
}
