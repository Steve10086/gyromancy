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
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;

class PositionOpSerializationTest {
    @Test
    void spacingSlotRoundTripsItsFixedWorldPose() {
        SpacingOp template = spacing(2, false);
        PositionContext context = context();
        PositionOp slot = template.instantiate(context).getFirst();
        PositionValue expected = slot.provide(context).orElseThrow();

        PositionOpSerialization.SerializedPosition serialized =
                PositionOpSerialization.encode(slot).orElseThrow();
        PositionOp loaded = PositionOpSerialization.decode(serialized);

        assertEquals(expected, loaded.provide(context).orElseThrow());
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

    private static PositionContext context() {
        Vec3 origin = new Vec3(1.0, 64.0, 2.0);
        SurfaceFrame frame = SurfaceFrame.facing(origin, new Vec3(0.0, 0.0, 1.0),
                new Vec3(0.0, 1.0, 0.0));
        return new PositionContext(null, null,
                new PositionContext.Reference(frame, origin),
                0L, 4.0, origin, Vec3.ZERO, frame.normal(), 0.0,
                RandomSource.create(7L), origin);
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
}
