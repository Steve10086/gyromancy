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

import java.util.ArrayList;
import java.util.List;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PositionClusterOpsTest {

    @Test
    void positionAddMergesMultiplePositionsAndAppliesOptionalVectorOffset() {
        GroupNode spacingA = spacingGroup("circle_outer", 2, 10, 2);
        GroupNode spacingB = spacingGroup("circle_outer", 2, 20, 2);

        PositionAddOp plainAdd = compileAs(PositionAddOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1), spacingA, spacingB));
        PositionAddOp shiftedAdd = compileAs(PositionAddOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 2),
                        spacingA, spacingB,
                        arrayNormalVectorGroup("outer_circle_1", 30)));

        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);
        List<PositionOp> plainInstances = plainAdd.instantiate(context(origin, origin, normal, 42L));
        List<PositionOp> shiftedInstances = shiftedAdd.instantiate(context(origin, origin, normal, 42L));

        assertEquals(4, plainInstances.size());
        assertEquals(4, shiftedInstances.size());

        PositionContext tick = context(origin, origin, normal, 42L);
        for (int i = 0; i < plainInstances.size(); i++) {
            PositionValue plain = plainInstances.get(i).provide(tick).orElseThrow();
            PositionValue shifted = shiftedInstances.get(i).provide(tick).orElseThrow();
            assertVectorEquals(plain.position().add(normal), shifted.position());
            assertVectorEquals(plain.direction(), shifted.direction());
        }

        // Verify serialization round-trip on an instantiated shifted PositionAddOp
        PositionOp freshShifted = shiftedAdd.instantiate(context(origin, origin, normal, 42L)).getFirst();
        PositionOpSerialization.SerializedPosition encoded =
                PositionOpSerialization.encode(freshShifted).orElseThrow();
        PositionOp decoded = PositionOpSerialization.decode(encoded);
        PositionValue expected = freshShifted.provide(tick).orElseThrow();
        PositionValue actual = decoded.provide(tick).orElseThrow();
        assertVectorEquals(expected.position(), actual.position());
        assertVectorEquals(expected.direction(), actual.direction());
    }

    @Test
    void positionSubtractRemovesPointsInsideSubtractedSpaceAndRespectsOffset() {
        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);

        // Identical shape at same origin -> every sampled point is subtracted
        GroupNode base = spacingGroup("circle_outer", 6, 100, 4);
        GroupNode sameSubtract = spacingGroup("outer_circle_1", 1, 120, 4);
        PositionSubtractOp fullSubtract = compileAs(PositionSubtractOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                        new SymbolNode(glyph("eliminate", SymbolRole.PARAMETER_RUNE, 2)),
                        base,
                        sameSubtract));

        List<PositionOp> afterFullSubtract = fullSubtract.instantiate(context(origin, origin, normal, 99L));
        assertTrue(afterFullSubtract.isEmpty(), "Subtracting an identical volume should remove all points");

        // Same subtract volume shifted far away along +Z via outer_circle_2 (scaled array normal: 10 blocks)
        GroupNode farOffset = scaledArrayNormalVectorGroup("outer_circle_2", 140, 10);
        PositionSubtractOp shiftedSubtract = compileAs(PositionSubtractOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 3),
                        new SymbolNode(glyph("eliminate", SymbolRole.PARAMETER_RUNE, 4)),
                        base,
                        sameSubtract,
                        farOffset));

        List<PositionOp> afterShiftedSubtract = shiftedSubtract.instantiate(context(origin, origin, normal, 99L));
        assertEquals(6, afterShiftedSubtract.size(),
                "Shifting the subtracted volume away should keep all base points");
    }

    @Test
    void towardOriginPointsTowardArrayOriginEveryTickAndFlipsWithRevert() {
        Vec3 origin = new Vec3(10.0, 64.0, 10.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);

        TowardOriginOp toward = compileAs(TowardOriginOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                        new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 2)),
                        new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 3)),
                        spacingGroup("circle_outer", 1, 10, 4)));

        TowardOriginOp away = compileAs(TowardOriginOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 4),
                        new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 5)),
                        new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 6)),
                        new SymbolNode(glyph("revert", SymbolRole.PARAMETER_RUNE, 7)),
                        spacingGroup("circle_outer", 1, 20, 4)));

        PositionOp towardInst = toward.instantiate(context(origin, origin, normal, 7L)).getFirst();
        PositionValue tick1 = towardInst.provide(context(origin, origin, normal, 7L)).orElseThrow();
        Vec3 expectedTick1 = origin.subtract(tick1.position()).normalize();
        assertVectorEquals(expectedTick1, tick1.direction());

        Vec3 movedOwner = new Vec3(14.0, 64.0, 10.0);
        PositionValue tick2 = towardInst.provide(context(origin, movedOwner, normal, 7L)).orElseThrow();
        assertVectorEquals(movedOwner, tick2.position());
        assertVectorEquals(new Vec3(-1.0, 0.0, 0.0), tick2.direction());

        PositionOp awayInst = away.instantiate(context(origin, origin, normal, 7L)).getFirst();
        awayInst.provide(context(origin, origin, normal, 7L));
        PositionValue awayTick2 = awayInst.provide(context(origin, movedOwner, normal, 7L)).orElseThrow();
        assertVectorEquals(new Vec3(1.0, 0.0, 0.0), awayTick2.direction());

        // Serialization round-trip
        PositionOp fresh = away.instantiate(context(origin, origin, normal, 7L)).getFirst();
        PositionOp decoded = PositionOpSerialization.decode(
                PositionOpSerialization.encode(fresh).orElseThrow());
        decoded.provide(context(origin, origin, normal, 7L));
        assertVectorEquals(new Vec3(1.0, 0.0, 0.0),
                decoded.provide(context(origin, movedOwner, normal, 7L)).orElseThrow().direction());
    }

    @Test
    void directionOpAppliesVectorDirectionAndFlipsWithRevert() {
        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 1.0, 0.0);

        DirectionOp dirOp = compileAs(DirectionOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                        new SymbolNode(glyph("arrow", SymbolRole.PARAMETER_RUNE, 2)),
                        spacingGroup("circle_outer", 1, 10, 2),
                        arrayNormalVectorGroup("outer_circle_1", 30)));

        DirectionOp revertedDirOp = compileAs(DirectionOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 3),
                        new SymbolNode(glyph("arrow", SymbolRole.PARAMETER_RUNE, 4)),
                        new SymbolNode(glyph("revert", SymbolRole.PARAMETER_RUNE, 5)),
                        spacingGroup("circle_outer", 1, 40, 2),
                        arrayNormalVectorGroup("outer_circle_1", 50)));

        PositionContext ctx = context(origin, new Vec3(2.0, 64.0, 0.0), normal, 11L);
        PositionOp inst = dirOp.instantiate(ctx).getFirst();
        assertVectorEquals(normal, inst.provide(ctx).orElseThrow().direction());
        assertVectorEquals(normal, inst.provide(ctx).orElseThrow().direction());

        PositionOp revInst = revertedDirOp.instantiate(ctx).getFirst();
        assertVectorEquals(normal.scale(-1.0), revInst.provide(ctx).orElseThrow().direction());

        // Serialization round-trip
        PositionOp fresh = revertedDirOp.instantiate(ctx).getFirst();
        PositionOp decoded = PositionOpSerialization.decode(
                PositionOpSerialization.encode(fresh).orElseThrow());
        assertVectorEquals(normal.scale(-1.0), decoded.provide(ctx).orElseThrow().direction());
    }

    @Test
    void directionOperatorsAddAutomaticallyAcrossNestedLayers() {
        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);
        Vec3 ownerPos = new Vec3(3.0, 64.0, 0.0);

        // EngagingOp (adds +Z) wrapping TowardOriginOp (at ownerPos=(3,64,0), adds -X) wrapping SpacingOp
        GroupNode towardAst = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 10),
                new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 11)),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 12)),
                spacingGroup("circle_outer", 1, 20, 2));
        EngagingOp stacked = compileAs(EngagingOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                        new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 2)),
                        towardAst));

        PositionContext ctx = context(origin, ownerPos, normal, 17L);
        PositionOp instance = stacked.instantiate(ctx).getFirst();

        PositionValue first = instance.provide(ctx).orElseThrow();
        Vec3 expectedFirst = origin.subtract(first.position()).normalize().add(normal);
        assertVectorEquals(expectedFirst, first.direction());

        PositionValue second = instance.provide(ctx).orElseThrow();
        Vec3 expectedSecond = new Vec3(-1.0, 0.0, 0.0).add(normal);
        assertVectorEquals(expectedSecond, second.direction());

        // DirectionOp(revert, vector=+Z) wrapping EngagingOp(+Z) -> (+Z) + (-Z) = (0, 0, 0)
        GroupNode engagingAst = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 40),
                new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 41)),
                spacingGroup("circle_outer", 1, 50, 2));
        DirectionOp cancelled = compileAs(DirectionOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 30),
                        new SymbolNode(glyph("arrow", SymbolRole.PARAMETER_RUNE, 31)),
                        new SymbolNode(glyph("revert", SymbolRole.PARAMETER_RUNE, 32)),
                        engagingAst,
                        arrayNormalVectorGroup("outer_circle_1", 60)));

        PositionOp cancelledInst = cancelled.instantiate(ctx).getFirst();
        assertVectorEquals(Vec3.ZERO, cancelledInst.provide(ctx).orElseThrow().direction());
        assertVectorEquals(Vec3.ZERO, cancelledInst.provide(ctx).orElseThrow().direction());
    }

    @Test
    void directionSecretTextWeightsScaleContributionsAndPlacementEmitNormalizesResult() {
        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);
        Vec3 ownerPos = new Vec3(3.0, 64.0, 0.0);

        // EngagingOp(weight=2 via secret_text_3) wrapping TowardOriginOp(weight=0.5 via secret_text_1 + secret_text_3)
        GroupNode weightedTowardAst = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 10),
                new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 11)),
                new SymbolNode(glyph("curl", SymbolRole.PARAMETER_RUNE, 12)),
                new SymbolNode(glyph("secret_text_1", SymbolRole.PARAMETER_RUNE, 13)),
                new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 14)),
                spacingGroup("circle_outer", 1, 20, 2));
        GroupNode weightedEngagingAst = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, 2)),
                new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 3)),
                weightedTowardAst);
        EngagingOp stacked = compileAs(EngagingOp.class, weightedEngagingAst);

        PositionContext ctx = context(origin, ownerPos, normal, 29L);
        PositionOp inst = stacked.instantiate(ctx).getFirst();
        inst.provide(ctx);
        // At ownerPos=(3,64,0): towardOrigin = (-1,0,0) * 0.5 = (-0.5,0,0), engaging = (0,0,1) * 2 = (0,0,2)
        assertVectorEquals(new Vec3(-0.5, 0.0, 2.0), inst.provide(ctx).orElseThrow().direction());

        // Serialization preserves weights on both EngagingOp and TowardOriginOp
        PositionOp fresh = stacked.instantiate(ctx).getFirst();
        PositionOp decoded = PositionOpSerialization.decode(
                PositionOpSerialization.encode(fresh).orElseThrow());
        decoded.provide(ctx);
        assertVectorEquals(new Vec3(-0.5, 0.0, 2.0), decoded.provide(ctx).orElseThrow().direction());

        // DirectionOp(weight=2 via secret_text_3) scales its vector sum by 2
        DirectionOp weightedDir = compileAs(DirectionOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 40),
                        new SymbolNode(glyph("arrow", SymbolRole.PARAMETER_RUNE, 41)),
                        new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 42)),
                        spacingGroup("circle_outer", 1, 50, 2),
                        arrayNormalVectorGroup("outer_circle_1", 70)));
        PositionOp dirInst = weightedDir.instantiate(ctx).getFirst();
        assertVectorEquals(new Vec3(0.0, 0.0, 2.0), dirInst.provide(ctx).orElseThrow().direction());

        // PlacementEmitOp normalizes the final emission direction to unit length
        PositionedGlyph emitCircle = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 80);
        PositionedGlyph split = glyph("split", SymbolRole.PARAMETER_RUNE, 81);
        CompileResult<CompiledOp> emitCompiled = com.astune.gyromancy.compile.operator.PlacementEmitOp.DEFINITION
                .compile(emitCircle, List.of(new OpInput.Rune(split)), List.of(
                        new OpInput.Rune(split),
                        new OpInput.RawGroup(weightedEngagingAst, List.of())));
        com.astune.gyromancy.compile.operator.PlacementEmitOp emitOp = assertInstanceOf(
                com.astune.gyromancy.compile.operator.PlacementEmitOp.class,
                assertInstanceOf(CompileResult.Success.class, emitCompiled).value());
        com.astune.gyromancy.compile.operator.EmitOp.Emission baseEmission =
                new com.astune.gyromancy.compile.operator.EmitOp.Emission(origin, Vec3.ZERO, 0.0, 1.0F, false);
        List<com.astune.gyromancy.compile.operator.EmitOp.Emission> emitted = emitOp.transformEmissions(
                List.of(baseEmission),
                com.astune.gyromancy.array.runtime.OpRuntimeContext.empty().withEmissionOrigin(origin));
        assertEquals(1, emitted.size());
        assertEquals(1.0, emitted.getFirst().velocity().length(), 1.0E-9);
    }

    @Test
    void randomDirectionOpAssignsIndependentWeightedDirectionsAndPersists() {
        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);

        RandomDirectionOp randomDir = compileAs(RandomDirectionOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                        new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 2)),
                        new SymbolNode(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, 3)),
                        spacingGroup("circle_outer", 4, 10, 4)));

        PositionContext ctx = context(origin, origin, normal, 123L);
        List<PositionOp> instances = randomDir.instantiate(ctx);
        assertEquals(4, instances.size());

        List<Vec3> directions = new ArrayList<>();
        for (PositionOp inst : instances) {
            Vec3 firstDir = inst.provide(ctx).orElseThrow().direction();
            Vec3 secondDir = inst.provide(ctx).orElseThrow().direction();
            assertEquals(2.0, firstDir.length(), 1.0E-9, "secret_text_3 should scale weight to 2.0");
            assertVectorEquals(firstDir, secondDir);
            directions.add(firstDir);
        }
        // Distinct instances receive independent random directions
        assertTrue(directions.get(0).distanceTo(directions.get(1)) > 1.0E-4);

        // Serialization round-trip preserves the assigned direction
        PositionOp fresh = randomDir.instantiate(context(origin, origin, normal, 123L)).getFirst();
        PositionOp decoded = PositionOpSerialization.decode(
                PositionOpSerialization.encode(fresh).orElseThrow());
        assertVectorEquals(fresh.provide(ctx).orElseThrow().direction(),
                decoded.provide(ctx).orElseThrow().direction());
    }

    @Test
    void spacingOpWithSplitProducesUniform3DGridWithExactQuantity() {
        Vec3 origin = new Vec3(0.0, 64.0, 0.0);
        Vec3 normal = new Vec3(0.0, 0.0, 1.0);

        // 4x4x4 box shape with quantity=8 and split -> exact 2x2x2 symmetric grid!
        GroupNode shape = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 20),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 21)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 22)),
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 23),
                        new SymbolNode(glyph("secret_text_4", SymbolRole.PARAMETER_RUNE, 24))),
                group(glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, 25),
                        new SymbolNode(glyph("secret_text_4", SymbolRole.PARAMETER_RUNE, 26))),
                group(glyph("outer_circle_2", SymbolRole.OUTER_CIRCLE, 27),
                        new SymbolNode(glyph("secret_text_4", SymbolRole.PARAMETER_RUNE, 28))));

        SpacingOp uniformSpacing = compileAs(SpacingOp.class,
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1),
                        new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, 2)),
                        new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, 3)),
                        new SymbolNode(glyph("secret_text_8", SymbolRole.PARAMETER_RUNE, 4)),
                        shape));

        PositionContext ctxA = context(origin, origin, normal, 1L);
        PositionContext ctxB = context(origin, origin, normal, 999L);
        List<PositionOp> instA = uniformSpacing.instantiate(ctxA);
        List<PositionOp> instB = uniformSpacing.instantiate(ctxB);
        assertEquals(8, instA.size());
        assertEquals(8, instB.size());

        // Deterministic regardless of RNG seed, and all 8 points are distinct & inside the box
        for (int i = 0; i < 8; i++) {
            Vec3 pA = instA.get(i).provide(ctxA).orElseThrow().position();
            Vec3 pB = instB.get(i).provide(ctxB).orElseThrow().position();
            assertVectorEquals(pA, pB);
            assertTrue(uniformSpacing.containsPoint(pA, ctxA, Vec3.ZERO));
            for (int j = i + 1; j < 8; j++) {
                Vec3 pOther = instA.get(j).initialPosition(ctxA).orElseThrow();
                assertTrue(pA.distanceTo(pOther) > 0.5, "Uniform grid points should be well-separated");
            }
        }
    }

    private static <T extends PositionOp> T compileAs(Class<T> type, GroupNode ast) {
        CompileResult<CompiledOp> compiled = new PositionCompiler(PositionOpDefinitions.definitions())
                .compile(new OpInput.RawGroup(ast, List.of()));
        if (compiled instanceof CompileResult.Failure<CompiledOp> failure) {
            throw new AssertionError("Compile failed: " + failure.diagnostics());
        }
        return assertInstanceOf(type,
                assertInstanceOf(CompileResult.Success.class, compiled).value());
    }

    private static GroupNode spacingGroup(String circleName, int quantity, int baseId, int diameter) {
        GroupNode shape = group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, baseId + 3),
                new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, baseId + 4)),
                new SymbolNode(glyph("split", SymbolRole.PARAMETER_RUNE, baseId + 5)),
                group(glyph("circle_outer", SymbolRole.OUTER_CIRCLE, baseId + 6),
                        new SymbolNode(glyph("secret_text_" + diameter, SymbolRole.PARAMETER_RUNE, baseId + 7))),
                group(glyph("outer_circle_1", SymbolRole.OUTER_CIRCLE, baseId + 8),
                        new SymbolNode(glyph("secret_text_" + diameter, SymbolRole.PARAMETER_RUNE, baseId + 9))),
                group(glyph("outer_circle_2", SymbolRole.OUTER_CIRCLE, baseId + 10),
                        new SymbolNode(glyph("secret_text_" + diameter, SymbolRole.PARAMETER_RUNE, baseId + 11))));
        List<ArrayNode> children = new ArrayList<>();
        children.add(new SymbolNode(glyph("fix", SymbolRole.PARAMETER_RUNE, baseId + 1)));
        children.add(new SymbolNode(glyph("secret_text_" + quantity, SymbolRole.PARAMETER_RUNE, baseId + 2)));
        children.add(shape);
        return group(glyph(circleName, SymbolRole.OUTER_CIRCLE, baseId), children.toArray(ArrayNode[]::new));
    }

    private static GroupNode arrayNormalVectorGroup(String circleName, int baseId) {
        return group(glyph(circleName, SymbolRole.OUTER_CIRCLE, baseId),
                new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, baseId + 1)));
    }

    private static GroupNode scaledArrayNormalVectorGroup(String circleName, int baseId, int scale) {
        return group(glyph(circleName, SymbolRole.OUTER_CIRCLE, baseId),
                new SymbolNode(glyph("engaging", SymbolRole.PARAMETER_RUNE, baseId + 1)),
                new SymbolNode(glyph("secret_text_" + scale, SymbolRole.PARAMETER_RUNE, baseId + 2)));
    }

    private static GroupNode group(PositionedGlyph boundary, ArrayNode... children) {
        return new GroupNode(boundary, new SequenceNode(List.of(children)));
    }

    private static PositionContext context(Vec3 origin, Vec3 ownerPosition, Vec3 normal, long seed) {
        Vec3 up = Math.abs(normal.y) > 0.9 ? new Vec3(0.0, 0.0, 1.0) : new Vec3(0.0, 1.0, 0.0);
        SurfaceFrame frame = SurfaceFrame.facing(origin, normal, up);
        return new PositionContext(null, null,
                new PositionContext.Reference(frame, origin),
                0L, 4.0, origin, Vec3.ZERO, frame.normal(), 0.0,
                RandomSource.create(seed), ownerPosition);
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
                0.0, 4.0, 0.0, 4.0,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFF00AA00)));
    }

    private static void assertVectorEquals(Vec3 expected, Vec3 actual) {
        assertEquals(expected.x, actual.x, 1.0E-9);
        assertEquals(expected.y, actual.y, 1.0E-9);
        assertEquals(expected.z, actual.z, 1.0E-9);
    }
}
