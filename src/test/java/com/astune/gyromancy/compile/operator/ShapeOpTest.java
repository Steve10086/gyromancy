package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.RectangularFieldShape;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.ArrayNodeCompiler;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.CompiledArray;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ShapeOpTest {
    @Test
    void splitSelectsARectangularShapeFromThreeSecretTextOps() {
        GroupNode ast = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                secretGroup(circle(4), 3),
                secretGroup(variant(5, 1), 3),
                secretGroup(variant(6, 2), 3));

        ShapeOp shape = compileShape(ast);
        RectangularFieldShape rectangle = assertInstanceOf(RectangularFieldShape.class,
                shape.materializedShape().orElseThrow());

        assertEquals(1.0F, rectangle.length());
        assertEquals(1.0F, rectangle.width());
        assertEquals(1.0F, rectangle.height());
    }

    @Test
    void emptyOuterCircleSelectsACircularShape() {
        GroupNode ast = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                secretGroup(circle(3), 4),
                secretGroup(variant(4, 1), 4),
                secretGroup(variant(5, 2), 4),
                group(circle(6)));

        ShapeOp shape = compileShape(ast);
        CircularFieldShape circle = assertInstanceOf(CircularFieldShape.class,
                shape.materializedShape().orElseThrow());

        assertEquals(2.0F, circle.length());
        assertEquals(2.0F, circle.width());
        assertEquals(2.0F, circle.height());
    }

    @Test
    void secretTextOpProvidesTheCompleteUncroppedBinaryValue() {
        CompileResult<CompiledArray> compiled = ArrayNodeCompiler.compile(
                secretGroup(circle(1), 1, 2, 7));
        @SuppressWarnings("unchecked")
        CompileResult.Success<CompiledArray> success =
                assertInstanceOf(CompileResult.Success.class, compiled);
        SecretTextOp value = assertInstanceOf(SecretTextOp.class, success.value().root());

        assertEquals(1 + 2 + 64, value.provide());
    }

    @Test
    void shapeDividesAndClampsTheSecretTextValue() {
        GroupNode ast = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                secretGroup(circle(4), 7),
                secretGroup(variant(5, 1), 7),
                secretGroup(variant(6, 2), 7));

        ShapeOp shape = compileShape(ast);
        RectangularFieldShape rectangle = assertInstanceOf(RectangularFieldShape.class,
                shape.materializedShape().orElseThrow());

        assertEquals(RectangularFieldShape.MAX_SIZE, rectangle.length());
        assertEquals(RectangularFieldShape.MAX_SIZE, rectangle.width());
        assertEquals(RectangularFieldShape.MAX_SIZE, rectangle.height());
    }

    @Test
    void threeSecretTextOpsMustUseTheQueueMarkersInOrder() {
        GroupNode duplicatePlain = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                secretGroup(circle(4), 3),
                secretGroup(circle(5), 3),
                secretGroup(variant(6, 2), 3));

        assertInstanceOf(CompileResult.Failure.class,
                ArrayNodeCompiler.compile(duplicatePlain));
    }

    @Test
    void shapeRejectsMissingOrDuplicateSizeInputsAndDuplicateSplit() {
        GroupNode missing = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                secretGroup(circle(4), 3),
                secretGroup(variant(5, 1), 3));
        assertInstanceOf(CompileResult.Failure.class, ArrayNodeCompiler.compile(missing));

        GroupNode duplicateSplit = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 4)),
                secretGroup(circle(5), 3),
                secretGroup(variant(6, 1), 3),
                secretGroup(variant(7, 2), 3));
        assertInstanceOf(CompileResult.Failure.class,
                ArrayNodeCompiler.compile(duplicateSplit));
    }

    @Test
    void projectileCompilationRejectsAFieldShapeChild() {
        GroupNode ast = group(circle(1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                secretGroup(circle(4), 3),
                secretGroup(variant(5, 1), 3),
                secretGroup(variant(6, 2), 3));
        ShapeOp shape = compileShape(ast);
        assertTrue(FieldOp.supportsChild(shape));

        CompileResult<CompiledOp> result = FireProjectileOp.create(shape.boundary(),
                List.of(), List.of(new OpInput.Op(shape)));
        CompileResult.Failure<CompiledOp> failure =
                assertInstanceOf(CompileResult.Failure.class, result);

        assertEquals("projectile_rejects_shape", failure.diagnostics().getFirst().code());
    }

    private static ShapeOp compileShape(GroupNode ast) {
        CompileResult<CompiledArray> result = ArrayNodeCompiler.compile(ast);
        @SuppressWarnings("unchecked")
        CompileResult.Success<CompiledArray> success =
                assertInstanceOf(CompileResult.Success.class, result);
        CompiledArray array = success.value();
        return assertInstanceOf(ShapeOp.class, array.root());
    }

    private static GroupNode secretGroup(PositionedGlyph boundary, int... secretTexts) {
        List<ArrayNode> children = new ArrayList<>();
        for (int secretText : secretTexts) {
            children.add(new SymbolNode(glyph("secret_text_" + secretText,
                    SymbolRole.PARAMETER_RUNE, 100 + secretText)));
        }
        return group(boundary, children.toArray(ArrayNode[]::new));
    }

    private static GroupNode group(PositionedGlyph circle, ArrayNode... children) {
        return new GroupNode(circle, new SequenceNode(List.of(children)));
    }

    private static PositionedGlyph circle(int id) {
        return glyph("circle_outer", SymbolRole.OUTER_CIRCLE, id);
    }

    private static PositionedGlyph variant(int id, int ordinal) {
        return glyph("outer_circle_" + ordinal, SymbolRole.OUTER_CIRCLE, id);
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id) {
        BlockPos pos = new BlockPos(0, 64, 0);
        return new PositionedGlyph(
                UUID.fromString("00000000-0000-0000-0000-" + String.format("%012d", id)),
                id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                0.9f,
                role,
                new Vec3(1.0, 0.0, 0.0),
                2.0,
                1.0,
                pos,
                0.0, 4.0, 0.0, 4.0,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFF00AA00)));
    }
}
