package com.astune.gyromancy.array.hint;

import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpDefinition;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.OpInputMatcher;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SyntaxModelTest {
    @Test
    void hoverReportsRuntimeOwnerCandidatesAndInputs() {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph fire = glyph("fire", SymbolRole.CENTER_SYMBOL, 2);
        PositionedGlyph arrow = glyph("arrow", SymbolRole.PARAMETER_RUNE, 3);
        GroupNode ast = group(circle, new SymbolNode(fire), new SymbolNode(arrow));

        OpDefinition first = definition("first");
        OpDefinition second = definition("second");
        SyntaxModel model = SyntaxModel.analyze(
                ast, List.of(first, second), List.of());

        SyntaxModel.Hover fireHover = model.hover(fire.glyphUuid()).orElseThrow();
        assertNotNull(fireHover.runtimeOp());
        assertEquals(ResourceLocation.fromNamespaceAndPath("gyromancy", "first"),
                fireHover.runtimeOp().id());
        assertEquals(2, fireHover.candidates().size());
        assertEquals(2, fireHover.inputs().size());

        SyntaxModel.Hover arrowHover = model.hover(arrow.glyphUuid()).orElseThrow();
        assertEquals(fireHover.runtimeOp(), arrowHover.runtimeOp());
        assertEquals(2, arrowHover.candidates().size());

        SyntaxModel.Hover circleHover = model.hover(circle.glyphUuid()).orElseThrow();
        assertEquals(fireHover.runtimeOp(), circleHover.runtimeOp());
        assertEquals(2, circleHover.candidates().size());
    }

    @Test
    void hoverReturnsEmptyOutsideTheStructure() {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph fire = glyph("fire", SymbolRole.CENTER_SYMBOL, 2);
        GroupNode ast = group(circle, new SymbolNode(fire));
        SyntaxModel model = SyntaxModel.analyze(
                ast, List.of(definition("only")), List.of());

        assertTrue(model.hover(UUID.randomUUID()).isEmpty());
    }

    private static OpDefinition definition(String id) {
        ResourceLocation location = ResourceLocation.fromNamespaceAndPath(
                "gyromancy", id);
        return new OpDefinition() {
            @Override
            public ResourceLocation id() {
                return location;
            }

            @Override
            public List<OpInputMatcher> match() {
                return List.of(OpInputMatcher.rune("fire"));
            }

            @Override
            public List<OpInputMatcher> accepted() {
                return List.of(OpInputMatcher.rune("arrow"));
            }

            @Override
            public CompileResult<CompiledOp> compile(
                    PositionedGlyph boundary, List<OpInput> matchedInputs,
                    List<OpInput> inputs) {
                return new CompileResult.Success<>(
                        new StubOp(location, boundary, inputs));
            }
        };
    }

    private static GroupNode group(PositionedGlyph boundary, ArrayNode... children) {
        return new GroupNode(boundary, new SequenceNode(List.of(children)));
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

    private record StubOp(ResourceLocation id, PositionedGlyph boundary,
                          List<OpInput> inputs) implements CompiledOp {
        private StubOp {
            inputs = List.copyOf(inputs);
        }

        @Override
        public int color() {
            return 0;
        }
    }
}
