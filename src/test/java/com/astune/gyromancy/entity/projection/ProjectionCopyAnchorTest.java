package com.astune.gyromancy.entity.projection;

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
import static org.junit.jupiter.api.Assertions.assertTrue;

class ProjectionCopyAnchorTest {
    private static final SurfaceFrame FRAME = new SurfaceFrame(
            Vec3.ZERO, new Vec3(1.0, 0.0, 0.0),
            new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, 1.0));
    private static final ResourceLocation CIRCLE =
            ResourceLocation.fromNamespaceAndPath("gyromancy", "circle_outer");

    @Test
    void projectionUsesDocumentBoundsEvenWhenLiveCircleGeometryIsStale() {
        UUID sourceId = UUID.randomUUID();
        UUID rootId = UUID.randomUUID();
        CanvasGlyph source = circle(sourceId, 0.40, 0.60);
        CanvasGlyph root = circle(rootId, 0.45, 0.55);
        CanvasDocument document = CanvasDocument.blank(3, 3)
                .withCompileCache(List.of(source, root), List.of());

        // Deliberately inconsistent live geometry: the projection must use the
        // authored document bounds, not this stale world rectangle.
        PositionedGlyph liveSource = new PositionedGlyph(
                sourceId, 1, CIRCLE, 1.0F, SymbolRole.OUTER_CIRCLE,
                Vec3.ZERO, 1.0, 1.0, BlockPos.ZERO,
                -10.0, -9.0, -10.0, -9.0,
                Set.of(), Optional.empty(), FRAME, ManaElements.EMPTY);

        CanvasDocument projected = WandProjectionService.copySelectedGlyphsForProjection(
                document, Set.of(rootId), liveSource, FRAME, 1);

        assertEquals(1, projected.glyphs().size());
        CanvasGlyph copied = projected.glyphs().getFirst();
        assertEquals(0.5, (copied.minX() + copied.maxX()) * 0.5, 1.0E-9);
        assertEquals(0.5, (copied.minY() + copied.maxY()) * 0.5, 1.0E-9);
        assertTrue(copied.minX() >= 0.0 && copied.maxX() <= 1.0);
        assertTrue(copied.minY() >= 0.0 && copied.maxY() <= 1.0);
    }

    @Test
    void projectingAnAuthoredRootMapsItToTheWholeCanvas() {
        UUID wrapperId = UUID.randomUUID();
        UUID rootId = UUID.randomUUID();
        UUID starId = UUID.randomUUID();
        CanvasGlyph wrapper = circle(wrapperId, 0.40, 0.60);
        CanvasGlyph root = circle(rootId, 0.45, 0.55);
        CanvasGlyph star = new CanvasGlyph(starId,
                ResourceLocation.fromNamespaceAndPath("gyromancy", "star"),
                1.0F, SymbolRole.CENTER_SYMBOL, 0.0, 0.0, 0.02, 0.02,
                0.48, 0.52, 0.48, 0.52, new int[0], ManaElements.EMPTY);
        CanvasDocument document = CanvasDocument.blank(3, 3)
                .withCompileCache(List.of(wrapper, root, star), List.of());

        CanvasDocument projected = WandProjectionService.copySelectedGlyphsForProjection(
                document, Set.of(rootId, starId), rootId, 1);

        CanvasGlyph copiedRoot = projected.glyphs().stream()
                .filter(glyph -> glyph.role() == SymbolRole.OUTER_CIRCLE)
                .findFirst().orElseThrow();
        assertEquals(0.0, copiedRoot.minX(), 1.0E-9);
        assertEquals(1.0, copiedRoot.maxX(), 1.0E-9);
        assertEquals(0.5, (copiedRoot.minX() + copiedRoot.maxX()) * 0.5, 1.0E-9);
    }

    private static CanvasGlyph circle(UUID id, double min, double max) {
        return new CanvasGlyph(id, CIRCLE, 1.0F, SymbolRole.OUTER_CIRCLE,
                0.0, 0.0, max - min, max - min, min, max, min, max,
                new int[0], ManaElements.EMPTY);
    }
}
