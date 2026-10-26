package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.api.symbol.SymbolTemplate;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.symbol.CircleOuterSymbol;
import com.astune.gyromancy.util.TemplateLoader;
import net.minecraft.resources.ResourceLocation;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class SpellArrayRasterizerTest {
    private static ResourceLocation id(String path) {
        return ResourceLocation.fromNamespaceAndPath("gyromancy", path);
    }

    private static SymbolTemplate starTemplate() {
        int[][] pattern = new int[32][32];
        pattern[16][15] = 1;
        pattern[16][16] = 1;
        return new SymbolTemplate(id("star"), pattern, 0, true, false,
                SymbolRole.CENTER_SYMBOL, 0xFFFF00FF);
    }

    private static CanvasGlyph glyph(SpellArrayRasterizer.Result result, UUID uuid) {
        return result.document().glyphs().stream()
                .filter(glyph -> glyph.glyphUuid().equals(uuid))
                .findFirst()
                .orElseThrow();
    }

    @Test
    void rasterizeEmitsGlyphPerNodeWithInfiniteMana() {
        SpellArrayConfig config = new SpellArrayConfig(4.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.0, SpellSymbolOrientation.RIGHT),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("star"), 0.5,
                                SpellSymbolOrientation.LEFT)))));

        SpellArrayRasterizer.Result result =
                SpellArrayRasterizer.rasterize(config, symbol -> starTemplate());

        assertEquals(4, result.document().glyphs().size());
        assertEquals(4, result.preOrderGlyphs().size());
        assertEquals(4, result.document().physicalWidth());
        assertEquals(4, result.document().physicalHeight());
        assertEquals(16, result.document().resolutionScale());

        CanvasGlyph root = glyph(result, result.preOrderGlyphs().get(0));
        assertEquals(CircleOuterSymbol.INSTANCE.id(), root.symbolId());
        assertEquals(SymbolRole.OUTER_CIRCLE, root.role());
        assertEquals(4.0, root.length(), 1.0E-9);
        assertFalse(root.cells().length == 0);

        List<CanvasGlyph> runes = result.document().glyphs().stream()
                .filter(glyph -> glyph.symbolId().equals(id("star")))
                .toList();
        assertEquals(2, runes.size());

        CanvasGlyph rightRune = runes.stream()
                .filter(glyph -> glyph.frontX() == 1.0 && glyph.frontY() == 0.0)
                .findFirst()
                .orElseThrow();
        assertEquals(SymbolRole.CENTER_SYMBOL, rightRune.role());
        assertEquals(1.0, rightRune.length(), 1.0E-9);

        CanvasGlyph leftRune = runes.stream()
                .filter(glyph -> glyph.frontX() == -1.0 && glyph.frontY() == 0.0)
                .findFirst()
                .orElseThrow();
        assertEquals(0.5, leftRune.length(), 1.0E-9);

        for (CanvasGlyph canvasGlyph : result.document().glyphs()) {
            assertTrue(canvasGlyph.cells().length > 0,
                    "every glyph must bake at least one pixel cell");
            for (double value : canvasGlyph.manaElements().values()) {
                assertEquals(SpellArrayRasterizer.INFINITE_MANA, value);
            }
        }
    }

    @Test
    void explicitGroupSizeDrivesInnerRingGlyphSize() {
        SpellArrayConfig config = new SpellArrayConfig(8.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.0, SpellSymbolOrientation.UP),
                new SpellArrayNodeSpec.Group(List.of(
                        new SpellArrayNodeSpec.Rune(id("star"), 0.5,
                                SpellSymbolOrientation.LEFT)), 2.0)));

        SpellArrayRasterizer.Result result =
                SpellArrayRasterizer.rasterize(config, symbol -> starTemplate());

        List<CanvasGlyph> circles = result.document().glyphs().stream()
                .filter(glyph -> glyph.role() == SymbolRole.OUTER_CIRCLE)
                .toList();
        assertEquals(2, circles.size());
        CanvasGlyph inner = circles.stream()
                .filter(glyph -> glyph.length() < 8.0)
                .findFirst()
                .orElseThrow();
        assertEquals(2.0, inner.length(), 1.0E-9);
        assertEquals(2.0, inner.width(), 1.0E-9);
    }

    @Test
    void childCircleKeepsItsConfiguredVariantSymbol() {
        SpellArrayConfig config = new SpellArrayConfig(8.0, List.of(
                new SpellArrayNodeSpec.Group(List.of(), 2.0, id("outer_circle_1"))));

        SpellArrayRasterizer.Result result =
                SpellArrayRasterizer.rasterize(config, symbol -> null);

        List<CanvasGlyph> circles = result.document().glyphs().stream()
                .filter(glyph -> glyph.role() == SymbolRole.OUTER_CIRCLE)
                .toList();
        assertEquals(2, circles.size());
        assertEquals(CircleOuterSymbol.INSTANCE.id(), circles.get(0).symbolId());
        assertEquals(id("outer_circle_1"), circles.get(1).symbolId());
    }

    @Test
    void variantCircleUsesTheResolvedMainlineTemplate() {
        SpellArrayConfig config = new SpellArrayConfig(8.0, List.of(
                new SpellArrayNodeSpec.Group(List.of(), 2.0, id("outer_circle_1"))));
        SymbolTemplate variant = new SymbolTemplate(
                id("outer_circle_1"),
                TemplateLoader.load("/assets/gyromancy/textures/symbol/outer_circle_1.png"),
                0, false, false, SymbolRole.OUTER_CIRCLE, 0xFFFFFFFF);

        SpellArrayRasterizer.Result result = SpellArrayRasterizer.rasterize(
                config, symbol -> symbol.equals(id("outer_circle_1")) ? variant : null);

        CanvasGlyph child = result.document().glyphs().stream()
                .filter(glyph -> glyph.symbolId().equals(id("outer_circle_1")))
                .findFirst()
                .orElseThrow();
        assertTrue(child.cells().length > 0);
    }

    @Test
    void unknownSymbolsAreSkippedWithoutBreakingTheRing() {
        SpellArrayConfig config = new SpellArrayConfig(4.0, List.of(
                new SpellArrayNodeSpec.Rune(id("star"), 1.0, SpellSymbolOrientation.UP),
                new SpellArrayNodeSpec.Rune(id("unknown"), 1.0, SpellSymbolOrientation.UP)));

        SpellArrayRasterizer.Result result =
                SpellArrayRasterizer.rasterize(config, symbol -> null);

        assertEquals(1, result.document().glyphs().size());
        assertEquals(SymbolRole.OUTER_CIRCLE, result.document().glyphs().getFirst().role());
    }

    @Test
    void emptyConfigIsRejected() {
        assertThrows(IllegalArgumentException.class, () ->
                SpellArrayRasterizer.rasterize(SpellArrayConfig.EMPTY, symbol -> starTemplate()));
    }
}
