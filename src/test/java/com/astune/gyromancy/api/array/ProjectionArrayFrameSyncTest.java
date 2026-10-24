package com.astune.gyromancy.api.array;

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

class ProjectionArrayFrameSyncTest {
    @Test
    void refreshGlyphUpdatesRootAndBoundFramesOfActiveArray() {
        MagicArrayManager manager = new MagicArrayManager();
        BlockPos pos = new BlockPos(4, 64, 4);
        UUID canvasId = UUID.randomUUID();
        SurfaceFrame original = SurfaceFrame.fromBlockFace(pos, Direction.NORTH);
        SurfaceFrame rotatedRoot = SurfaceFrame.facing(
                Vec3.atCenterOf(pos), new Vec3(1.0, 0.0, 0.0), new Vec3(0.0, 1.0, 0.0));
        SurfaceFrame rotatedRune = SurfaceFrame.facing(
                Vec3.atCenterOf(pos), new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, 1.0));

        PositionedGlyph root = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1,
                pos, original, canvasId);
        PositionedGlyph rune = glyph("star", SymbolRole.PARAMETER_RUNE, 2,
                pos, original, canvasId);
        manager.registerGlyph(root);
        manager.registerGlyph(rune);

        UUID arrayId = UUID.randomUUID();
        manager.registerArrayObj(new ArrayObject(arrayId, root, List.of(root, rune), Map.of()));

        manager.refreshGlyph(withSurface(root, rotatedRoot));
        ArrayObject refreshedRoot = manager.getArrayObj(arrayId);
        assertEquals(rotatedRoot.normal(), refreshedRoot.rootCircleGlyph().surface().normal());

        manager.refreshGlyph(withSurface(rune, rotatedRune));
        ArrayObject refreshedRune = manager.getArrayObj(arrayId);
        assertEquals(rotatedRune.normal(), refreshedRune.boundGlyphs().stream()
                .filter(glyph -> glyph.glyphUuid().equals(rune.glyphUuid()))
                .findFirst().orElseThrow().surface().normal());
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id,
                                         BlockPos pos, SurfaceFrame surface, UUID canvasId) {
        return new PositionedGlyph(
                new UUID(0L, id), id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                1.0F, role, surface.axisU(), 1.0, 1.0, pos,
                0.0, 1.0, 0.0, 1.0,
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
