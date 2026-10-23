package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.ink.InkRegistry;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class ProjectionAstInheritanceTest {
    private static final double OUTER_SIZE = 3.0;
    private static final int PHYSICAL_SIZE = 3;
    private static final SurfaceFrame FRAME = new SurfaceFrame(
            Vec3.ZERO, new Vec3(1.0, 0.0, 0.0),
            new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, -1.0));

    @Test
    void projectedGeometryKeepsRunesInTheirSourceCircles() {
        UUID sourceId = UUID.randomUUID();
        UUID rootId = UUID.randomUUID();
        UUID loopId = UUID.randomUUID();
        UUID nestedId = UUID.randomUUID();
        UUID fireId = UUID.randomUUID();

        CanvasDocument source = new CanvasDocument(PHYSICAL_SIZE, PHYSICAL_SIZE, 1,
                new int[256], new int[256],
                List.of(
                        canvasGlyph(sourceId, circleSymbol(), SymbolRole.OUTER_CIRCLE,
                                0.5175, 0.0, 0.0486),
                        canvasGlyph(rootId, circleSymbol(), SymbolRole.OUTER_CIRCLE,
                                0.5175, 0.0, 0.01458),
                        canvasGlyph(loopId, loopSymbol(), SymbolRole.PARAMETER_RUNE,
                                0.5175, 0.009477, 0.5),
                        canvasGlyph(nestedId, circleSymbol(), SymbolRole.OUTER_CIRCLE,
                                0.5175, 0.0, 0.004374),
                        canvasGlyph(fireId, fireSymbol(), SymbolRole.CENTER_SYMBOL,
                                0.5175, 0.002843, 0.5)),
                List.of());

        PositionedGlyph sourceCircle = positioned(sourceId, 1,
                circleSymbol(), SymbolRole.OUTER_CIRCLE,
                0.5175, 0.0, 0.0486, ManaElements.EMPTY);

        CanvasDocument projected = WandProjectionService.copySelectedGlyphsForProjection(
                source, Set.of(rootId, loopId, nestedId, fireId),
                sourceCircle, FRAME, InkRegistry.CREATIVE_MANA_ID);

        List<CanvasGlyph> copied = projected.glyphs();
        assertEquals(4, copied.size());

        MagicArrayManager manager = new MagicArrayManager();
        for (int index = 0; index < copied.size(); index++) {
            manager.registerGlyph(toPositioned(copied.get(index), index + 1));
        }

        PositionedGlyph root = manager.getGlyph(copied.get(0).glyphUuid());
        PositionedGlyph loop = manager.getGlyph(copied.get(1).glyphUuid());
        PositionedGlyph nested = manager.getGlyph(copied.get(2).glyphUuid());
        PositionedGlyph fire = manager.getGlyph(copied.get(3).glyphUuid());

        assertNull(manager.parentCircle(root));
        assertEquals(root.glyphUuid(), parentGlyphUuid(manager, loop));
        assertEquals(root.glyphUuid(), parentGlyphUuid(manager, nested));
        assertEquals(nested.glyphUuid(), parentGlyphUuid(manager, fire));
    }

    private static CanvasGlyph canvasGlyph(UUID uuid, ResourceLocation symbol,
                                           SymbolRole role, double centerU,
                                           double centerV, double halfSize) {
        return new CanvasGlyph(uuid, symbol, 1.0F, role, 0, 0,
                halfSize * 2.0, halfSize * 2.0,
                0.5 + (centerU - halfSize) / OUTER_SIZE,
                0.5 + (centerU + halfSize) / OUTER_SIZE,
                0.5 - (centerV + halfSize) / OUTER_SIZE,
                0.5 - (centerV - halfSize) / OUTER_SIZE,
                new int[0], ManaElements.EMPTY);
    }

    private static PositionedGlyph positioned(UUID uuid, int glyphId, ResourceLocation symbol,
                                              SymbolRole role, double centerU, double centerV,
                                              double halfSize, ManaElements manaElements) {
        return new PositionedGlyph(uuid, glyphId, symbol, 1.0F, role,
                Vec3.ZERO, halfSize * 2.0, halfSize * 2.0, BlockPos.ZERO,
                centerU - halfSize, centerU + halfSize,
                centerV - halfSize, centerV + halfSize,
                Set.of(), Optional.empty(), FRAME, manaElements);
    }

    private static PositionedGlyph toPositioned(CanvasGlyph glyph, int glyphId) {
        return new PositionedGlyph(glyph.glyphUuid(), glyphId, glyph.symbolId(),
                glyph.confidence(), glyph.role(), Vec3.ZERO, glyph.length(), glyph.width(),
                BlockPos.ZERO,
                (glyph.minX() - 0.5) * PHYSICAL_SIZE,
                (glyph.maxX() - 0.5) * PHYSICAL_SIZE,
                (0.5 - glyph.maxY()) * PHYSICAL_SIZE,
                (0.5 - glyph.minY()) * PHYSICAL_SIZE,
                Set.of(), Optional.empty(), FRAME, glyph.manaElements());
    }

    private static UUID parentGlyphUuid(MagicArrayManager manager, PositionedGlyph glyph) {
        PositionedGlyph parent = manager.parentCircle(glyph);
        return parent == null ? null : parent.glyphUuid();
    }

    private static ResourceLocation circleSymbol() {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", "circle_outer");
    }

    private static ResourceLocation loopSymbol() {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", "loop");
    }

    private static ResourceLocation fireSymbol() {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", "fire");
    }
}
