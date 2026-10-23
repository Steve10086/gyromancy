package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;

class ProjectionOpBatchTest {
    private static final ResourceLocation CIRCLE =
            ResourceLocation.fromNamespaceAndPath("gyromancy", "circle_outer");

    @Test
    void batchSizeIsTenPercentWithAtLeastOneEmission() {
        assertEquals(0, ProjectionOp.batchSize(0));
        assertEquals(1, ProjectionOp.batchSize(1));
        assertEquals(1, ProjectionOp.batchSize(3));
        assertEquals(1, ProjectionOp.batchSize(10));
        assertEquals(3, ProjectionOp.batchSize(25));
    }

    @Test
    void projectionRootPrefersTheTopLevelSelectedCircle() {
        UUID wrapperId = UUID.randomUUID();
        UUID rootId = UUID.randomUUID();
        UUID nestedId = UUID.randomUUID();
        CanvasGlyph wrapper = circle(wrapperId, 0.20, 0.80);
        CanvasGlyph root = circle(rootId, 0.40, 0.60);
        CanvasGlyph nested = circle(nestedId, 0.45, 0.55);
        CanvasDocument document = CanvasDocument.blank(3, 3)
                .withCompileCache(List.of(wrapper, root, nested), List.of());

        UUID selectedRoot = ProjectionOp.projectionRootGlyphId(
                document, Set.of(rootId, nestedId), positioned(wrapperId));

        assertEquals(rootId, selectedRoot);
    }

    private static CanvasGlyph circle(UUID id, double min, double max) {
        return new CanvasGlyph(id, CIRCLE, 1.0F, SymbolRole.OUTER_CIRCLE,
                0.0, 0.0, max - min, max - min, min, max, min, max,
                new int[0], ManaElements.EMPTY);
    }

    private static PositionedGlyph positioned(UUID id) {
        SurfaceFrame frame = new SurfaceFrame(
                Vec3.ZERO, new Vec3(1.0, 0.0, 0.0),
                new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, 1.0));
        return new PositionedGlyph(id, 1, CIRCLE, 1.0F, SymbolRole.OUTER_CIRCLE,
                Vec3.ZERO, 1.0, 1.0, BlockPos.ZERO,
                -0.5, 0.5, -0.5, 0.5,
                Set.of(), Optional.empty(), frame, ManaElements.EMPTY);
    }
}
