package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PlacementEmitOpTest {
    @Test
    void loopMarksThePlacementAsDynamicAndContributesOnePayload() {
        PlacementEmitOp op = compile(true);

        assertTrue(op.dynamic());
        List<EntityPayload> payloads = new ArrayList<>();
        op.contributeEntityPayloads(payloads, OpRuntimeContext.empty());
        assertInstanceOf(PlacementDirectionPayload.class, payloads.getFirst());
    }

    @Test
    void placementWithoutLoopStaysStaticAndContributesNothing() {
        PlacementEmitOp op = compile(false);

        assertFalse(op.dynamic());
        List<EntityPayload> payloads = new ArrayList<>();
        op.contributeEntityPayloads(payloads, OpRuntimeContext.empty());
        assertTrue(payloads.isEmpty());
    }

    private static PlacementEmitOp compile(boolean loop) {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph split = glyph("split", SymbolRole.PARAMETER_RUNE, 2);
        List<OpInput> inputs = new ArrayList<>();
        inputs.add(new OpInput.Rune(split));
        if (loop) {
            inputs.add(new OpInput.Rune(glyph("loop", SymbolRole.PARAMETER_RUNE, 3)));
        }
        CompileResult<CompiledOp> compiled = PlacementEmitOp.DEFINITION.compile(
                circle, List.of(new OpInput.Rune(split)), inputs);
        return assertInstanceOf(PlacementEmitOp.class,
                assertInstanceOf(CompileResult.Success.class, compiled).value());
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
