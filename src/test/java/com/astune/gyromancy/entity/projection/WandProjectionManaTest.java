package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.spell.SpellArrayModel;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.ink.InkRegistry;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.Arrays;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotEquals;

class WandProjectionManaTest {
    @Test
    void everyProjectedGlyphUsesCompositeIdAndSolvesByPixelAreaWithoutFixedBonus() {
        CanvasDocument projected = WandProjectionService.copyForProjection(
                sourceWithTwoGlyphs(), InkRegistry.WIND_MANA_INK_ID);

        assertEquals(InkRegistry.WIND_MANA_INK_ID, projected.strokeEffectAt(0, 0));
        assertEquals(InkRegistry.WIND_MANA_INK_ID, projected.strokeEffectAt(1, 0));
        assertEquals(InkRegistry.WIND_MANA_INK_ID, projected.strokeEffectAt(2, 0));
        assertEquals(InkRegistry.WIND_MANA_INK_ID, projected.strokeEffectAt(3, 0));
        assertEquals(2, projected.glyphs().size());
        projected.glyphs().forEach(glyph -> {
            assertEquals(4.0, glyph.manaElements().at(ElementType.MANA));
            assertEquals(4.0, glyph.manaElements().at(ElementType.WIND));
            for (ElementType element : ElementType.values()) {
                if (element == ElementType.MANA || element == ElementType.WIND) continue;
                assertEquals(0.0, glyph.manaElements().at(element));
            }
        });
    }

    @Test
    void manaOnlyProjectionRetainsTheExistingManaOnlyBehavior() {
        CanvasDocument projected = WandProjectionService.copyForProjection(
                sourceWithTwoGlyphs(), InkRegistry.MANA_INK_ID);

        projected.glyphs().forEach(glyph -> {
            assertEquals(4.0, glyph.manaElements().at(ElementType.MANA));
            for (ElementType element : ElementType.values()) {
                if (element == ElementType.MANA) continue;
                assertEquals(0.0, glyph.manaElements().at(element));
            }
        });
    }

    @Test
    void selectedGeometryOnlyGlyphsKeepTheirInfiniteMana() {
        UUID circleUuid = UUID.randomUUID();
        UUID runeUuid = UUID.randomUUID();
        CanvasDocument source = geometryOnlySource(circleUuid, runeUuid);
        SurfaceFrame frame = new SurfaceFrame(
                Vec3.ZERO, new Vec3(1.0, 0.0, 0.0),
                new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, -1.0));
        PositionedGlyph sourceCircle = new PositionedGlyph(
                UUID.randomUUID(), 1, outerSymbol(), 1.0F, SymbolRole.OUTER_CIRCLE,
                Vec3.ZERO, 4.0, 4.0, BlockPos.ZERO,
                -2.0, 2.0, -2.0, 2.0, Set.of(), Optional.empty(), frame, infiniteMana());

        CanvasDocument projected = WandProjectionService.copySelectedGlyphsForProjection(
                source, Set.of(circleUuid, runeUuid), sourceCircle, frame,
                InkRegistry.CREATIVE_MANA_ID);

        assertEquals(2, projected.glyphs().size());
        projected.glyphs().forEach(glyph -> {
            assertEquals(infiniteMana(), glyph.manaElements());
            assertNotEquals(circleUuid, glyph.glyphUuid());
            assertNotEquals(runeUuid, glyph.glyphUuid());
        });
    }

    @Test
    void fallbackSelectedCopyKeepsGeometryOnlyMana() {
        UUID circleUuid = UUID.randomUUID();
        UUID runeUuid = UUID.randomUUID();

        CanvasDocument projected = WandProjectionService.copySelectedGlyphsForProjection(
                geometryOnlySource(circleUuid, runeUuid),
                Set.of(circleUuid, runeUuid), InkRegistry.CREATIVE_MANA_ID);

        assertEquals(2, projected.glyphs().size());
        projected.glyphs().forEach(glyph ->
                assertEquals(infiniteMana(), glyph.manaElements()));
    }

    @Test
    void selectedCellBackedGlyphsStillSolveManaFromRaster() {
        CanvasGlyph rune = new CanvasGlyph(UUID.randomUUID(), runeSymbol(), 1.0F,
                SymbolRole.PARAMETER_RUNE, 0, 0, 1, 1,
                0.25, 0.75, 0.25, 0.75, new int[]{0, 1}, ManaElements.EMPTY);
        CanvasDocument source = new CanvasDocument(
                2, 2, 1, new int[256], new int[256], List.of(rune), List.of());
        SurfaceFrame frame = new SurfaceFrame(
                Vec3.ZERO, new Vec3(1.0, 0.0, 0.0),
                new Vec3(0.0, 1.0, 0.0), new Vec3(0.0, 0.0, -1.0));
        PositionedGlyph sourceCircle = new PositionedGlyph(
                UUID.randomUUID(), 1, outerSymbol(), 1.0F, SymbolRole.OUTER_CIRCLE,
                Vec3.ZERO, 2.0, 2.0, BlockPos.ZERO,
                -1.0, 1.0, -1.0, 1.0, Set.of(), Optional.empty(), frame, ManaElements.EMPTY);

        CanvasDocument projected = WandProjectionService.copySelectedGlyphsForProjection(
                source, Set.of(rune.glyphUuid()), sourceCircle, frame,
                InkRegistry.MANA_INK_ID);

        assertEquals(1, projected.glyphs().size());
        ManaElements elements = projected.glyphs().getFirst().manaElements();
        assertEquals(8.0, elements.at(ElementType.MANA));
        for (ElementType element : ElementType.values()) {
            if (element == ElementType.MANA) continue;
            assertEquals(0.0, elements.at(element));
        }
    }

    private static CanvasDocument geometryOnlySource(UUID circleUuid, UUID runeUuid) {
        CanvasGlyph circle = new CanvasGlyph(circleUuid, outerSymbol(), 1.0F,
                SymbolRole.OUTER_CIRCLE, 0, 0, 2, 2,
                0.25, 0.75, 0.25, 0.75, new int[0], infiniteMana());
        CanvasGlyph rune = new CanvasGlyph(runeUuid, runeSymbol(), 1.0F,
                SymbolRole.PARAMETER_RUNE, 0, 0, 0.5, 0.5,
                0.45, 0.55, 0.45, 0.55, new int[0], infiniteMana());
        return new CanvasDocument(4, 4, 1, new int[256], new int[256],
                List.of(circle, rune), List.of());
    }

    private static ManaElements infiniteMana() {
        double[] values = new double[ElementType.COUNT];
        Arrays.fill(values, SpellArrayModel.INFINITE_MANA);
        return new ManaElements(values);
    }

    private static ResourceLocation outerSymbol() {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", "circle_outer");
    }

    private static ResourceLocation runeSymbol() {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", "star");
    }

    private static CanvasDocument sourceWithTwoGlyphs() {
        CanvasGlyph center = new CanvasGlyph(UUID.randomUUID(),
                ResourceLocation.fromNamespaceAndPath("gyromancy", "test_center"),
                1.0F, SymbolRole.CENTER_SYMBOL, 0, 0, 1, 1,
                0, 1, 0, 1, new int[]{0, 1});
        CanvasGlyph outer = new CanvasGlyph(UUID.randomUUID(),
                ResourceLocation.fromNamespaceAndPath("gyromancy", "test_outer"),
                1.0F, SymbolRole.OUTER_CIRCLE, 0, 0, 1, 1,
                0, 1, 0, 1, new int[]{2, 3});
        return new CanvasDocument(2, 1, 1, new int[256], new int[256],
                List.of(center, outer), List.of());
    }
}
