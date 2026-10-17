package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.RandomSource;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpacingOpSamplerTest {
    @Test
    void samplerKeepsSlotCountAndRemapsLocalOffsetsThroughTheLiveOrigin() {
        SpacingOp spacing = spacing(2);
        PositionContext first = context(new Vec3(1.0, 64.0, 2.0));
        PositionOp.PoseSampler sampler = spacing.openSampler(first);

        assertEquals(2, sampler.slotCount());
        PositionValue slot0 = sampler.pose(0, first).orElseThrow();
        PositionValue slot1 = sampler.pose(1, first).orElseThrow();

        PositionContext moved = context(new Vec3(11.0, 64.0, 2.0));
        PositionValue moved0 = sampler.pose(0, moved).orElseThrow();
        PositionValue moved1 = sampler.pose(1, moved).orElseThrow();

        assertVectorEquals(slot0.position().add(10.0, 0.0, 0.0), moved0.position());
        assertVectorEquals(slot1.position().add(10.0, 0.0, 0.0), moved1.position());
        assertVectorEquals(first.facing(), moved0.direction());
        assertTrue(sampler.pose(2, first).isEmpty());
        assertTrue(sampler.pose(-1, first).isEmpty());
    }

    @Test
    void defaultSamplerFreezesTheInitialSnapshotForEveryOtherProvider() {
        ScriptedPositionOp provider = new ScriptedPositionOp();
        PositionContext first = context(new Vec3(1.0, 64.0, 2.0));
        PositionOp.PoseSampler sampler = provider.openSampler(first);

        assertEquals(1, sampler.slotCount());
        PositionValue frozen = sampler.pose(0, first).orElseThrow();
        provider.values = List.of(new PositionValue(
                new Vec3(99.0, 99.0, 99.0), new Vec3(1.0, 0.0, 0.0)));

        assertVectorEquals(frozen.position(), sampler.pose(0, first).orElseThrow().position());
        assertTrue(sampler.pose(1, first).isEmpty());
    }

    private static SpacingOp spacing(int quantity) {
        PositionedGlyph boundary = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph fix = glyph("fix", SymbolRole.PARAMETER_RUNE, 2);
        PositionedGlyph secret = glyph("secret_text_" + quantity, SymbolRole.PARAMETER_RUNE, 3);
        CompileResult<CompiledOp> compiled = SpacingOp.DEFINITION.compile(
                OpResolveContext.forPosition(boundary), boundary,
                List.of(new OpInput.Rune(fix)),
                List.of(new OpInput.Rune(fix), new OpInput.Rune(secret)));
        return assertInstanceOf(SpacingOp.class,
                assertInstanceOf(CompileResult.Success.class, compiled).value());
    }

    private static PositionContext context(Vec3 origin) {
        SurfaceFrame frame = SurfaceFrame.facing(origin, new Vec3(0.0, 0.0, 1.0),
                new Vec3(0.0, 1.0, 0.0));
        double size = 4.0;
        return new PositionContext(Optional.empty(), Optional.empty(),
                Optional.of(new PositionContext.Reference(frame, origin)),
                0L, size, origin, Vec3.ZERO, frame.normal(), 0.0, RandomSource.create(7L));
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id) {
        BlockPos pos = new BlockPos(0, 64, 0);
        return new PositionedGlyph(
                UUID.fromString("00000000-0000-0000-0000-" + String.format("%012d", id)),
                id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                0.9F,
                role,
                new Vec3(1.0, 0.0, 0.0),
                2.0,
                1.0,
                pos,
                0.0,
                4.0,
                0.0,
                4.0,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFF00AA00)));
    }

    private static void assertVectorEquals(Vec3 expected, Vec3 actual) {
        assertEquals(expected.x, actual.x, 1.0E-9);
        assertEquals(expected.y, actual.y, 1.0E-9);
        assertEquals(expected.z, actual.z, 1.0E-9);
    }

    private static final class ScriptedPositionOp extends PositionOp {
        private List<PositionValue> values = List.of(new PositionValue(
                new Vec3(2.0, 64.0, 2.0), new Vec3(0.0, 0.0, 1.0)));

        private ScriptedPositionOp() {
            super(ResourceLocation.fromNamespaceAndPath("gyromancy", "scripted_position"),
                    null, List.of(), 0);
        }

        @Override
        protected List<PositionValue> providePositions(PositionContext context) {
            return values;
        }
    }
}
