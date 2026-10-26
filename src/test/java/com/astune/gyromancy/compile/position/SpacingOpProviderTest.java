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

class SpacingOpProviderTest {
    @Test
    void instantiateExpandsIntoIndependentStaticWorldPositions() {
        SpacingOp spacing = spacing(3, false);
        PositionContext context = context(new Vec3(1.0, 64.0, 2.0));

        List<PositionOp> instances = spacing.instantiate(context);

        assertEquals(3, instances.size());
        for (PositionOp instance : instances) {
            Optional<PositionValue> provided = instance.provide(context);
            assertTrue(provided.isPresent());
            PositionValue value = provided.get();
            assertVectorEquals(context.facing(), value.direction());
            assertTrue(Double.isFinite(value.position().x));
            assertTrue(Double.isFinite(value.position().y));
            assertTrue(Double.isFinite(value.position().z));
            assertTrue(instance.provide(context).isEmpty());
        }
    }

    @Test
    void revertStartsFromTheSourceFacingAndFlipsIt() {
        SpacingOp spacing = spacing(2, true);
        PositionContext context = context(new Vec3(4.0, 64.0, 4.0));

        List<PositionOp> instances = spacing.instantiate(context);

        assertEquals(2, instances.size());
        for (PositionOp instance : instances) {
            PositionValue value = instance.provide(context).orElseThrow();
            assertVectorEquals(context.facing().scale(-1.0), value.direction());
        }
    }

    private static SpacingOp spacing(int quantity, boolean reverted) {
        PositionedGlyph boundary = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph fix = glyph("fix", SymbolRole.PARAMETER_RUNE, 2);
        PositionedGlyph secret = glyph("secret_text_" + quantity, SymbolRole.PARAMETER_RUNE, 3);
        List<OpInput> inputs = new java.util.ArrayList<>();
        inputs.add(new OpInput.Rune(fix));
        inputs.add(new OpInput.Rune(secret));
        if (reverted) inputs.add(new OpInput.Rune(glyph("revert", SymbolRole.PARAMETER_RUNE, 4)));
        CompileResult<CompiledOp> compiled = SpacingFactoryDefinition.INSTANCE.compile(
                OpResolveContext.forPosition(boundary), boundary,
                List.of(new OpInput.Rune(fix)), inputs);
        return assertInstanceOf(SpacingOp.class,
                assertInstanceOf(CompileResult.Success.class, compiled).value());
    }

    private static PositionContext context(Vec3 origin) {
        SurfaceFrame frame = SurfaceFrame.facing(origin, new Vec3(0.0, 0.0, 1.0),
                new Vec3(0.0, 1.0, 0.0));
        return new PositionContext(Optional.empty(), Optional.empty(),
                Optional.of(new PositionContext.Reference(frame, origin)),
                0L, 4.0, origin, Vec3.ZERO, frame.normal(), 0.0, RandomSource.create(7L));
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
}
