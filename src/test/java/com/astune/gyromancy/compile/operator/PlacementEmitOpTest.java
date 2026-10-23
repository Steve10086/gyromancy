package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import com.astune.gyromancy.compile.position.PositionOp;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PlacementEmitOpTest {
    @Test
    void loopWithoutAPositionChainOnlyAffectsInitialOrientation() {
        PlacementEmitOp op = compile(true);
        EmitOp.Emission original = new EmitOp.Emission(
                new Vec3(1.0, 2.0, 3.0), Vec3.ZERO, 0.0, 1.0F, false);

        List<EmitOp.Emission> emissions = op.transformEmissions(
                List.of(original), OpRuntimeContext.empty()
                        .withEmissionOrigin(original.position()));

        assertTrue(op.dynamic());
        assertEquals(List.of(original), emissions);
        assertTrue(emissions.getFirst().payloads().isEmpty());
    }

    @Test
    void placementWithoutLoopStaysStaticAndCarriesNoPayload() {
        PlacementEmitOp op = compile(false);
        EmitOp.Emission original = new EmitOp.Emission(
                new Vec3(1.0, 2.0, 3.0), Vec3.ZERO, 0.0, 1.0F, false);

        List<EmitOp.Emission> emissions = op.transformEmissions(
                List.of(original), OpRuntimeContext.empty()
                        .withEmissionOrigin(original.position()));

        assertFalse(op.dynamic());
        assertEquals(List.of(original), emissions);
        assertTrue(emissions.getFirst().payloads().isEmpty());
    }

    @Test
    void everyPositionSlotOwnsItsEmissionAndPayload() {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph split = glyph("split", SymbolRole.PARAMETER_RUNE, 2);
        PositionedGlyph fix = glyph("fix", SymbolRole.PARAMETER_RUNE, 3);
        PositionedGlyph quantity = glyph("secret_text_2", SymbolRole.PARAMETER_RUNE, 4);
        GroupNode spacing = new GroupNode(circle,
                new SequenceNode(List.of(new SymbolNode(fix), new SymbolNode(quantity))));
        List<OpInput> inputs = List.of(
                new OpInput.Rune(split),
                new OpInput.RawGroup(spacing, List.of()));
        CompileResult<CompiledOp> compiled = PlacementEmitOp.DEFINITION.compile(
                circle, List.of(new OpInput.Rune(split)), inputs);
        PlacementEmitOp placement = assertInstanceOf(PlacementEmitOp.class,
                assertInstanceOf(CompileResult.Success.class, compiled).value());
        EmitOp.Emission original = new EmitOp.Emission(
                new Vec3(1.0, 2.0, 3.0), Vec3.ZERO, 0.0, 1.0F, false);

        List<EmitOp.Emission> emissions = placement.transformEmissions(
                List.of(original), OpRuntimeContext.empty()
                        .withEmissionOrigin(original.position()));

        assertTrue(emissions.size() > 1);
        Set<Vec3> positions = new HashSet<>();
        for (EmitOp.Emission emission : emissions) {
            positions.add(emission.position());
            assertEquals(1, emission.payloads().size());
            PlacementDirectionPayload payload = assertInstanceOf(
                    PlacementDirectionPayload.class, emission.payloads().getFirst());
            assertInstanceOf(PositionOp.class, payload.positionOp());
        }
        assertEquals(emissions.size(), positions.size());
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
