package com.astune.gyromancy.array.compile.opfactory;

import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
import com.astune.gyromancy.compile.operator.EmitOp;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class OpFactoryBinderTest {
    private static final OpFactorySchema SCHEMA = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.shape("shape", 0, 1))
            .parameter(OpFactoryParameter.vector("vector", 0, 1))
            .queue("structure", "shape", "vector")
            .build();

    private static final OpFactorySchema PROJECTION = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.compiled("emit", EmitOp.class, 0, 1))
            .parameter(OpFactoryParameter.rawGroup("source", 1, 1,
                    group -> group.boundary() != null
                            && group.boundary().role() == SymbolRole.OUTER_CIRCLE))
            .queue("projection", "emit", "source")
            .build();

    @Test
    void queueOrdinalZeroBindsPlainCircleAndOrdinalOneStripsTheWrapper() {
        GroupNode shape = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)));
        GroupNode vectorPayload = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 3),
                new SymbolNode(glyph("arrow", SymbolRole.PARAMETER_RUNE, 4)));
        GroupNode vectorWrapper = group(
                glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, 5), vectorPayload);

        CompileResult<OpFactoryArguments> result = new OpFactoryBinder(SCHEMA).bind(List.of(
                new OpInput.RawGroup(shape, List.of()),
                new OpInput.RawGroup(vectorWrapper, List.of())));

        OpFactoryArguments arguments = assertInstanceOf(OpFactoryArguments.class,
                assertInstanceOf(CompileResult.Success.class, result).value());
        assertEquals(shape, arguments.first("shape").orElseThrow().payload());
        assertEquals(vectorPayload, arguments.first("vector").orElseThrow().payload());
        assertEquals(1, arguments.first("vector").orElseThrow().markerOrdinal());
    }

    @Test
    void unknownMarkerAndDuplicatePlainMemberAreRejected() {
        GroupNode plain = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1));
        CompileResult<OpFactoryArguments> duplicate = new OpFactoryBinder(SCHEMA).bind(List.of(
                new OpInput.RawGroup(plain, List.of()),
                new OpInput.RawGroup(plain, List.of())));
        assertTrue(duplicate instanceof CompileResult.Failure);

        GroupNode unknown = group(glyph("outer_circle_2", SymbolRole.OUTER_CIRCLE, 2));
        CompileResult<OpFactoryArguments> unknownResult = new OpFactoryBinder(SCHEMA).bind(
                List.of(new OpInput.RawGroup(unknown, List.of())));
        assertTrue(unknownResult instanceof CompileResult.Failure);
    }

    private static final OpFactorySchema SOURCE = OpFactorySchema.builder()
            .parameter(OpFactoryParameter.source("source", 0, 1,
                    group -> group.boundary() != null
                            && group.boundary().role() == SymbolRole.OUTER_CIRCLE))
            .build();

    @Test
    void sourceParameterBindsRawAndCompiledSourceGroups() {
        GroupNode rawGroup = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1));
        OpFactoryArguments rawArguments = assertInstanceOf(OpFactoryArguments.class,
                assertInstanceOf(CompileResult.Success.class,
                        new OpFactoryBinder(SOURCE).bind(List.of(
                                new OpInput.RawGroup(rawGroup, List.of())))).value());
        assertEquals(rawGroup, rawArguments.first("source").orElseThrow().sourceGroup());

        GroupNode sourceGroup = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 2));
        CompiledOp sourceOp = new CompiledOp() {
            @Override
            public ResourceLocation id() {
                return ResourceLocation.fromNamespaceAndPath("gyromancy", "source_probe");
            }

            @Override
            public PositionedGlyph boundary() {
                return sourceGroup.boundary();
            }

            @Override
            public List<OpInput> inputs() {
                return List.of();
            }

            @Override
            public int color() {
                return 0;
            }
        };
        OpFactoryArguments compiledArguments = assertInstanceOf(OpFactoryArguments.class,
                assertInstanceOf(CompileResult.Success.class,
                        new OpFactoryBinder(SOURCE).bind(List.of(
                                new OpInput.Op(sourceOp, sourceGroup)))).value());
        assertEquals(sourceGroup, compiledArguments.first("source").orElseThrow().sourceGroup());
    }

    @Test
    void queuedRawGroupAfterCompiledMemberDoesNotBindAtPlainOrdinal() {
        GroupNode plain = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1));

        CompileResult<OpFactoryArguments> result = new OpFactoryBinder(PROJECTION).bind(
                List.of(new OpInput.RawGroup(plain, List.of())));

        assertTrue(result instanceof CompileResult.Failure);
    }

    @Test
    void queuedRawGroupBindsAtItsDeclaredOrdinal() {
        GroupNode wrapped = group(glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, 1));

        CompileResult<OpFactoryArguments> result = new OpFactoryBinder(PROJECTION).bind(
                List.of(new OpInput.RawGroup(wrapped, List.of())));

        OpFactoryArguments arguments = assertInstanceOf(OpFactoryArguments.class,
                assertInstanceOf(CompileResult.Success.class, result).value());
        assertEquals(1, arguments.first("source").orElseThrow().markerOrdinal());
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
