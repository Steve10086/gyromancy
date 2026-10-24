package com.astune.gyromancy.api.array;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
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

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertSame;

class MagicArrayBatchRefreshTest {
    @Test
    void bulkRefreshPreservesActiveArrayStateAndUpdatesFramesTogether() {
        MagicArrayManager manager = new MagicArrayManager();
        BlockPos pos = new BlockPos(2, 64, 2);
        UUID canvasId = UUID.randomUUID();
        SurfaceFrame original = SurfaceFrame.fromBlockFace(pos, Direction.NORTH);
        SurfaceFrame rotated = SurfaceFrame.facing(
                Vec3.atCenterOf(pos), new Vec3(1.0, 0.0, 0.0), new Vec3(0.0, 1.0, 0.0));

        PositionedGlyph outer = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1,
                pos, original, canvasId, 0.0, 2.0);
        PositionedGlyph rune = glyph("star", SymbolRole.PARAMETER_RUNE, 2,
                pos, original, canvasId, 0.6, 1.4);
        manager.registerGlyphs(List.of(outer, rune));

        double[] manaValues = new double[ElementType.COUNT];
        manaValues[ElementType.LIGHT.ordinal()] = 12.0;
        ManaElements mana = new ManaElements(manaValues);
        UUID arrayId = UUID.randomUUID();
        manager.registerArrayObj(new ArrayObject(
                arrayId, outer, List.of(outer, rune), 77L, Map.of("key", "value"), mana));

        PositionedGlyph rotatedOuter = withSurface(outer, rotated);
        PositionedGlyph rotatedRune = withSurface(rune, rotated);
        manager.refreshGlyphs(List.of(rotatedOuter, rotatedRune));

        ArrayObject refreshed = manager.getArrayObj(arrayId);
        assertEquals(arrayId, refreshed.arrayId());
        assertEquals(rotated.normal(), refreshed.rootCircleGlyph().surface().normal());
        assertEquals(rotated.normal(), refreshed.boundGlyphs().get(1).surface().normal());
        assertEquals(77L, refreshed.compilationEffectEndTick());
        assertEquals(Map.of("key", "value"), refreshed.scratchData());
        assertEquals(mana, refreshed.manaElements());
        assertSame(refreshed, manager.getArrayObjsForCanvas(canvasId).getFirst());
        assertEquals(2, manager.getGlyphsForCanvas(canvasId).size());
        assertEquals(outer.glyphUuid(),
                manager.parentCircle(refreshed.boundGlyphs().get(1)).glyphUuid());
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id,
                                         BlockPos pos, SurfaceFrame surface, UUID canvasId,
                                         double min, double max) {
        return new PositionedGlyph(
                new UUID(0L, id), id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                1.0F, role, surface.axisU(), max - min, max - min, pos,
                min, max, min, max,
                Set.of(new PixelPos(pos, Direction.NORTH, id, id, 0xFF00AA00)),
                Optional.of(canvasId), surface);
    }

    private static PositionedGlyph withSurface(PositionedGlyph glyph, SurfaceFrame surface) {
        return new PositionedGlyph(
                glyph.glyphUuid(), glyph.glyphId(), glyph.symbolId(), glyph.confidence(),
                glyph.role(), glyph.front(), glyph.length(), glyph.width(), glyph.worldPos(),
                glyph.minWorldX(), glyph.maxWorldX(), glyph.minWorldY(), glyph.maxWorldY(),
                glyph.pixels(), glyph.sourceCanvasId(), surface, glyph.manaElements());
    }
}
