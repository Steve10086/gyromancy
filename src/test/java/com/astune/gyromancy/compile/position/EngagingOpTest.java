package com.astune.gyromancy.compile.position;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.ArrayNode;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.PositionCompiler;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.array.compile.SymbolNode;
import com.astune.gyromancy.compile.operator.CompiledOp;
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

class EngagingOpTest {
    @Test
    void instantiateWrapsEveryInnerPositionAndKeepsItsFirstWorldPose() {
        EngagingOp engaging = compile(false);
        PositionContext context = context(new Vec3(1.0, 64.0, 2.0),
                new Vec3(7.0, 65.0, 8.0));

        List<PositionOp> instances = engaging.instantiate(context);

        assertEquals(2, instances.size());
        for (PositionOp instance : instances) {
            PositionValue first = instance.provide(context).orElseThrow();
            assertVectorEquals(context.facing(), first.direction());
            PositionValue second = instance.provide(context).orElseThrow();
            assertVectorEquals(context.ownerPosition(), second.position());
            assertVectorEquals(context.facing(), second.direction());
        }
    }

    @Test
    void serializedWrapperRebuildsItsOwnInnerPositionChain() {
        EngagingOp engaging = compile(false);
        PositionContext context = context(new Vec3(1.0, 64.0, 2.0),
                new Vec3(7.0, 65.0, 8.0));
        PositionOp wrapper = engaging.instantiate(context).getFirst();
        PositionValue initial = wrapper.provide(context).orElseThrow();

        PositionOpSerialization.SerializedPosition serialized =
                PositionOpSerialization.encode(wrapper).orElseThrow();
        PositionOp loaded = PositionOpSerialization.decode(serialized);

        assertEquals(initial.position(), loaded.provide(context).orElseThrow().position());
        assertEquals(context.ownerPosition(),
                loaded.provide(context).orElseThrow().position());
    }

    @Test
    void revertFlipsTheSourceFacing() {
        EngagingOp engaging = compile(true);
        PositionContext context = context(new Vec3(1.0, 64.0, 2.0),
                new Vec3(7.0, 65.0, 8.0));

        for (PositionOp instance : engaging.instantiate(context)) {
            PositionValue first = instance.provide(context).orElseThrow();
            assertVectorEquals(context.facing().scale(-1.0), first.direction());
            PositionValue second = instance.provide(context).orElseThrow();
            assertVectorEquals(context.facing().scale(-1.0), second.direction());
        }
    }

    private static EngagingOp compile(boolean reverted) {
        PositionedGlyph circle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        PositionedGlyph engaging = glyph("engaging", SymbolRole.PARAMETER_RUNE, 2);
        PositionedGlyph fix = glyph("fix", SymbolRole.PARAMETER_RUNE, 3);
        PositionedGlyph quantity = glyph("secret_text_2", SymbolRole.PARAMETER_RUNE, 4);
        GroupNode spacing = group(circle, new SymbolNode(fix), new SymbolNode(quantity));
        ArrayNode[] children = reverted
                ? new ArrayNode[]{new SymbolNode(engaging), spacing,
                new SymbolNode(glyph("revert", SymbolRole.PARAMETER_RUNE, 5))}
                : new ArrayNode[]{new SymbolNode(engaging), spacing};
        GroupNode ast = group(circle, children);

        CompileResult<CompiledOp> compiled = new PositionCompiler(
                PositionOpDefinitions.definitions())
                .compile(new OpInput.RawGroup(ast, List.of()));
        return assertInstanceOf(EngagingOp.class,
                assertInstanceOf(CompileResult.Success.class, compiled).value());
    }

    private static GroupNode group(PositionedGlyph boundary, ArrayNode... children) {
        return new GroupNode(boundary, new SequenceNode(List.of(children)));
    }

    private static PositionContext context(Vec3 origin, Vec3 ownerPosition) {
        SurfaceFrame frame = SurfaceFrame.facing(origin, new Vec3(0.0, 0.0, 1.0),
                new Vec3(0.0, 1.0, 0.0));
        return new PositionContext(null, null,
                new PositionContext.Reference(frame, origin),
                0L, 4.0, origin, Vec3.ZERO, frame.normal(), 0.0,
                RandomSource.create(7L), ownerPosition);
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
