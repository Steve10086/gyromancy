package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.ink.InkRegistry;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;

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
