package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayCompilePipeline;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.CompiledArray;
import com.astune.gyromancy.array.compile.FactoryRuntimeParser;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.LocalCompiler;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.array.compile.RuntimeModel;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.StaticResolveContext;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.OpResolveContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpacingFactoryMigrationTest {
    @Test
    void factoryStructureResolvesShapeAndVectorBeforeTheLocalCompiler() {
        SpacingOp factory = compileFactorySpacing(true);
        assertTrue(factory.needsFactoryResolution());

        CompiledArray parsed = parse(factory);
        SpacingOp resolved = assertInstanceOf(SpacingOp.class, parsed.root());
        assertFalse(resolved.needsFactoryResolution());
        assertTrue(resolved.inputs().stream()
                .anyMatch(input -> input instanceof OpInput.Op op
                        && op.operator() instanceof com.astune.gyromancy.compile.operator.ShapeOp));
        assertTrue(resolved.inputs().stream()
                .anyMatch(input -> input instanceof OpInput.Op op
                        && op.operator() instanceof com.astune.gyromancy.compile.vector.VectorOp));

        RuntimeModel runtime = materialize(parsed);
        assertInstanceOf(SpacingOp.class, runtime.root());
    }

    @Test
    void oldVectorStructureIsRejectedByTheFactoryRoute() {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph fix = glyph("fix", SymbolRole.PARAMETER_RUNE, 2);
        PositionedGlyph quantity = glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 3);
        GroupNode oldVector = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 7),
                vectorPayload(10));
        List<OpInput> inputs = List.of(
                new OpInput.Rune(fix),
                new OpInput.Rune(quantity),
                new OpInput.RawGroup(oldVector, List.of()));

        SpacingOp compiled = assertInstanceOf(SpacingOp.class,
                assertInstanceOf(CompileResult.Success.class,
                        SpacingFactoryDefinition.INSTANCE.compile(
                                OpResolveContext.forPosition(circle), circle,
                                List.of(new OpInput.Rune(fix)), inputs)).value());
        CompileResult<CompiledArray> parsed = new FactoryRuntimeParser().parse(
                new CompiledArray(compiled, circle, List.of(), 0));

        assertInstanceOf(CompileResult.Failure.class, parsed);
    }

    @Test
    void pipelineRunsFactoryParserBeforeTheLocalCompiler() {
        GroupNode ast = factoryAst(true);
        StaticResolveContext context = new StaticResolveContext(
                null, null, List.of(SpacingFactoryDefinition.INSTANCE), ast.boundary(), List.of());
        ArrayCompilePipeline.Result result = assertInstanceOf(ArrayCompilePipeline.Result.class,
                assertInstanceOf(CompileResult.Success.class,
                        new ArrayCompilePipeline(List.of(SpacingFactoryDefinition.INSTANCE))
                                .compileDetailed(ast, context, false)).value());

        SpacingOp runtime = assertInstanceOf(SpacingOp.class, result.runtimeModel().root());
        assertFalse(runtime.needsFactoryResolution());
        assertTrue(runtime.inputs().stream()
                .anyMatch(input -> input instanceof OpInput.Op op
                        && op.operator() instanceof com.astune.gyromancy.compile.operator.ShapeOp));
    }

    private static SpacingOp compileFactorySpacing(boolean withVector) {
        GroupNode ast = factoryAst(withVector);
        return assertInstanceOf(SpacingOp.class,
                assertInstanceOf(CompileResult.Success.class,
                        new PositionCompiler(PositionOpDefinitions.definitions())
                                .compile(new OpInput.RawGroup(ast, List.of()))).value());
    }

    private static GroupNode factoryAst(boolean withVector) {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph fix = glyph("fix", SymbolRole.PARAMETER_RUNE, 2);
        PositionedGlyph quantity = glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 3);
        PositionedGlyph shapeCircle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 4);
        PositionedGlyph shapeFix = glyph("fix", SymbolRole.PARAMETER_RUNE, 5);
        PositionedGlyph shapeSplit = glyph("split", SymbolRole.PARAMETER_RUNE, 6);
        GroupNode shape = group(shapeCircle, new SymbolNode(shapeFix),
                new SymbolNode(shapeSplit),
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 21),
                        new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 22))),
                group(glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, 23),
                        new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 24))),
                group(glyph("outer_circle_2", SymbolRole.OUTER_CIRCLE, 25),
                        new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 26))));

        java.util.List<ArrayNode> children = new java.util.ArrayList<>();
        children.add(new SymbolNode(fix));
        children.add(new SymbolNode(quantity));
        children.add(shape);
        if (withVector) {
            children.add(group(glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, 7),
                    vectorPayload(10)));
        }
        return group(circle, children.toArray(ArrayNode[]::new));
    }

    private static GroupNode vectorPayload(int firstId) {
        return group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, firstId),
                new SymbolNode(glyph("arrow", SymbolRole.PARAMETER_RUNE, firstId + 1)));
    }

    private static CompiledArray parse(CompiledOp root) {
        CompiledArray model = new CompiledArray(root, root.boundary(), List.of(), 0);
        return assertInstanceOf(CompiledArray.class,
                assertInstanceOf(CompileResult.Success.class,
                        new FactoryRuntimeParser().parse(model)).value());
    }

    private static RuntimeModel materialize(CompiledArray model) {
        return assertInstanceOf(RuntimeModel.class,
                assertInstanceOf(CompileResult.Success.class,
                        new LocalCompiler().compile(model)).value());
    }

    private static GroupNode group(PositionedGlyph boundary, ArrayNode... children) {
        return new GroupNode(boundary, new SequenceNode(List.of(children)));
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id) {
        BlockPos pos = new BlockPos(0, 64, 0);
        return new PositionedGlyph(
                UUID.fromString(String.format("00000000-0000-0000-0000-%012d", id)),
                id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                0.9F,
                role,
                new Vec3(1.0, 0.0, 0.0),
                2.0,
                1.0,
                pos,
                0.0, 4.0, 0.0, 4.0,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFF00AA00)));
    }
}
