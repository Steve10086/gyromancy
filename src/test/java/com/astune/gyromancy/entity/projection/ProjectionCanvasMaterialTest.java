package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ProjectionCanvasMaterialTest {
    @Test
    void structureOnlyProjectionUsesDebugMaterial() {
        assertTrue(document(new int[256], List.of(glyph()))
                .hasStructureButEmptyRaster());
    }

    @Test
    void rasterContentKeepsNormalMaterial() {
        int[] colors = new int[256];
        colors[0] = 0xFFFFFFFF;

        assertFalse(document(colors, List.of(glyph()))
                .hasStructureButEmptyRaster());
    }

    @Test
    void blankProjectionDoesNotUseDebugMaterial() {
        assertFalse(document(new int[256], List.of())
                .hasStructureButEmptyRaster());
    }

    private static CanvasDocument document(int[] colors, List<CanvasGlyph> glyphs) {
        return new CanvasDocument(1, 1, 1, colors, new int[256], glyphs, List.of());
    }

    private static CanvasGlyph glyph() {
        return new CanvasGlyph(UUID.randomUUID(),
                ResourceLocation.fromNamespaceAndPath("gyromancy", "star"),
                1.0F, SymbolRole.PARAMETER_RUNE, 0, 0, 1, 1,
                0.25, 0.75, 0.25, 0.75, new int[0], ManaElements.EMPTY);
    }
}
