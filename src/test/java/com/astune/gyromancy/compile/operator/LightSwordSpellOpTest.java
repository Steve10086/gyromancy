package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.*;
import com.astune.gyromancy.array.runtime.OpRuntimeContext;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Map;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;
import static org.junit.jupiter.api.Assertions.*;

class LightSwordSpellOpTest {
    private final PositionedGlyph boundary = glyph("circle_outer", 0, 4);
    private final SymbolNode star = new SymbolNode(glyph("star", 1, 1));
    private final SymbolNode motion = new SymbolNode(glyph("motion", 2, 1));

    @Test
    void discoveredDefinitionWinsOverBothSingleRuneSpells() {
        assertTrue(OpDefinitionRegistry.definitions().stream()
                .anyMatch(definition -> definition.id().equals(LightSwordSpellOp.ID)));
        assertTrue(LightSwordSpellOp.DEFINITION.accepted().isEmpty());
        LightSwordSpellOp op = assertInstanceOf(LightSwordSpellOp.class, compiled(group(star, motion)).root());
        assertEquals(2F, op.scale());
        assertTrue(op.childOps().isEmpty());
        for (ElementType element : ElementType.values()) {
            assertEquals(element == ElementType.LIGHT ? 20.0 : 0.0, op.getCost().at(element));
        }
    }

    @Test
    void extraRunesAndBothCompiledAndRawStructuresAreRejected() {
        SymbolNode arrow = new SymbolNode(glyph("arrow", 3, 1));
        GroupNode executable = new GroupNode(glyph("circle_outer", 4, 1),
                new SequenceNode(List.of(new SymbolNode(glyph("fire", 5, 1)))));
        GroupNode raw = new GroupNode(glyph("circle_outer", 6, 1), new SequenceNode(List.of()));
        for (ArrayNode extra : List.of(arrow, executable, raw)) {
            assertInstanceOf(CompileResult.Failure.class, compiler().compile(group(star, motion, extra)));
        }
    }

    @Test
    void summonCapturesHalfTheLiveArraySizeAndItsFacing() {
        LightSwordSpellOp op = (LightSwordSpellOp) compiled(group(star, motion)).root();
        SurfaceFrame frame = SurfaceFrame.facing(
                new Vec3(20, 80, 30), new Vec3(1, 0, 0), new Vec3(0, 1, 0));
        PositionedGlyph live = new PositionedGlyph(boundary.glyphUuid(), boundary.glyphId(),
                boundary.symbolId(), boundary.confidence(), boundary.role(), boundary.front(),
                8, 8, boundary.worldPos(), boundary.minWorldX(), boundary.maxWorldX(),
                boundary.minWorldY(), boundary.maxWorldY(), boundary.pixels(), boundary.sourceCanvasId(), frame);
        ArrayObject array = new ArrayObject(UUID.randomUUID(), live, List.of(live), Map.of());
        OpRuntimeContext context = new OpRuntimeContext(null, op).withArray(array, boundary);
        LightSwordSpellOp.SummonParameters summon = op.summonParameters(context);
        assertEquals(4F, summon.size());
        assertTrue(frame.normal().distanceTo(summon.facing()) < 1E-6);
        assertTrue(context.positionFor(boundary).add(frame.normal().scale(4)).distanceTo(summon.position()) < 1E-6);
    }

    @Test
    void summonFollowsTheLiveArrayEvenWhenTheReferenceRootIsLive() {
        SurfaceFrame initial = SurfaceFrame.facing(
                new Vec3(0, 64, 0), new Vec3(0, 0, 1), new Vec3(0, 1, 0));
        SurfaceFrame moved = SurfaceFrame.facing(
                new Vec3(12, 70, -3), new Vec3(1, 0, 0), new Vec3(0, 1, 0));
        UUID rootId = UUID.randomUUID();
        UUID boundaryId = UUID.randomUUID();
        PositionedGlyph compiledRoot = glyph(rootId, "root", 1, 8, SymbolRole.OUTER_CIRCLE, initial);
        PositionedGlyph compiledBoundary = glyph(
                boundaryId, "sword_circle", 2, 8, SymbolRole.OUTER_CIRCLE, initial);
        PositionedGlyph liveRoot = glyph(rootId, "root", 1, 8, SymbolRole.OUTER_CIRCLE, moved);
        PositionedGlyph liveBoundary = glyph(
                boundaryId, "sword_circle", 2, 8, SymbolRole.OUTER_CIRCLE, moved);
        PositionedGlyph starRune = glyph(
                UUID.randomUUID(), "star", 3, 1, SymbolRole.CENTER_SYMBOL, initial);
        PositionedGlyph motionRune = glyph(
                UUID.randomUUID(), "motion", 4, 1, SymbolRole.PARAMETER_RUNE, initial);

        @SuppressWarnings("unchecked")
        LightSwordSpellOp op = (LightSwordSpellOp) ((CompileResult.Success<CompiledOp>)
                LightSwordSpellOp.DEFINITION.compile(compiledBoundary,
                        List.of(new OpInput.Rune(starRune), new OpInput.Rune(motionRune)),
                        List.of(new OpInput.Rune(starRune), new OpInput.Rune(motionRune))))
                .value();
        ArrayObject array = new ArrayObject(UUID.randomUUID(), liveRoot,
                List.of(liveRoot, liveBoundary), Map.of());
        // Deliberately pass the live root as the reference, mirroring the
        // runtime tick path. Live geometry must win over the snapshot.
        OpRuntimeContext context = new OpRuntimeContext(null, op).withArray(array, liveRoot);

        float size = op.scale(context);
        Vec3 expected = liveBoundary.center().add(moved.normal().scale(size));
        assertTrue(expected.distanceTo(op.summonParameters(context).position()) < 1.0E-6);
    }

    @Test
    void summonUsesItsOwnBoundaryInsteadOfAnExplicitActivationOrigin() {
        LightSwordSpellOp op = (LightSwordSpellOp) compiled(group(star, motion)).root();
        SurfaceFrame frame = SurfaceFrame.facing(
                new Vec3(30, 64, 40), new Vec3(0, 0, 1), new Vec3(0, 1, 0));
        PositionedGlyph liveBoundary = glyph(
                boundary.glyphUuid(), "circle_outer", boundary.glyphId(), 4,
                SymbolRole.OUTER_CIRCLE, frame);
        PositionedGlyph root = glyph(
                UUID.randomUUID(), "root", 9, 8, SymbolRole.OUTER_CIRCLE, frame);
        ArrayObject array = new ArrayObject(UUID.randomUUID(), root,
                List.of(root, liveBoundary), Map.of());
        Vec3 explicitOrigin = new Vec3(100, 64, 100);
        OpRuntimeContext context = new OpRuntimeContext(null, op)
                .at(explicitOrigin, frame.normal())
                .withArray(array, root);

        LightSwordSpellOp.SummonParameters summon = op.summonParameters(context);

        Vec3 expected = liveBoundary.center().add(frame.normal().scale(op.scale(context)));
        assertTrue(expected.distanceTo(summon.position()) < 1.0E-6);
        Vec3 rootAnchored = explicitOrigin.add(frame.normal().scale(op.scale(context)));
        assertTrue(rootAnchored.distanceTo(summon.position()) > 1.0E-6);
    }

    private CompiledArray compiled(GroupNode group) {
        @SuppressWarnings("unchecked")
        CompileResult.Success<CompiledArray> result = (CompileResult.Success<CompiledArray>)
                assertInstanceOf(CompileResult.Success.class, compiler().compile(group));
        return result.value();
    }
    private StaticCompiler compiler() { return new StaticCompiler(OpDefinitionRegistry.definitions()); }
    private GroupNode group(ArrayNode... children) {
        return new GroupNode(boundary, new SequenceNode(List.of(children)));
    }
    private static PositionedGlyph glyph(String name, int id, double size) {
        BlockPos pos = new BlockPos(0, 64, 0);
        return new PositionedGlyph(UUID.randomUUID(), id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name), 0.9F,
                id == 0 ? SymbolRole.OUTER_CIRCLE : SymbolRole.PARAMETER_RUNE,
                new Vec3(0, 0, 1), size, size, pos, 0, size, 0, size,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFFFFFFFF)));
    }

    private static PositionedGlyph glyph(UUID uuid, String name, int id, double size,
                                         SymbolRole role, SurfaceFrame surface) {
        double half = size * 0.5;
        return new PositionedGlyph(uuid, id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name), 0.9F, role,
                surface.axisU(), size, size, BlockPos.ZERO,
                -half, half, -half, half, Set.of(), Optional.empty(), surface,
                ManaElements.EMPTY);
    }
}