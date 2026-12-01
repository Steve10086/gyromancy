package com.astune.gyromancy.block;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.canvas.CanvasArrayRecord;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.recipe.CarvingStructureMatcher;
import com.astune.gyromancy.registry.ModEnchantments;
import com.astune.gyromancy.rune.RuneCarvingMenu;
import com.astune.gyromancy.symbol.ManaPixelDetector;
import com.astune.painter.api.CanvasData;
import com.astune.painter.api.CanvasFace;
import com.astune.painter.api.PixelMatrix;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ManaInfusedStoneBricksTest {

    @Test
    void clockwiseStepsComputesHorizontalRotationDelta() {
        assertEquals(0, ManaInfusedCanvasTransform.clockwiseSteps(Direction.NORTH, Direction.NORTH));
        assertEquals(1, ManaInfusedCanvasTransform.clockwiseSteps(Direction.NORTH, Direction.EAST));
        assertEquals(2, ManaInfusedCanvasTransform.clockwiseSteps(Direction.NORTH, Direction.SOUTH));
        assertEquals(3, ManaInfusedCanvasTransform.clockwiseSteps(Direction.NORTH, Direction.WEST));
        assertEquals(1, ManaInfusedCanvasTransform.clockwiseSteps(Direction.WEST, Direction.NORTH));
    }

    @Test
    void stripGlyphMarksRemovesGlyphAndSymbolLayersWhilePreservingManaAndPixels() {
        PixelMatrix pixels = new PixelMatrix(16, 16);
        pixels.setPixel(3, 5, 0xFF00AAFF);
        int[] mana = new int[256];
        int[] glyphIds = new int[256];
        int[] symbolIds = new int[256];
        mana[5 * 16 + 3] = 10;
        glyphIds[5 * 16 + 3] = 42;
        symbolIds[5 * 16 + 3] = 7;

        Map<String, int[]> effects = new HashMap<>();
        effects.put(ManaPixelDetector.MANA_EFFECT_KEY, mana);
        effects.put(ManaPixelDetector.GLYPH_ID_KEY, glyphIds);
        effects.put(ManaPixelDetector.SYMBOL_ID_KEY, symbolIds);

        CanvasFace face = new CanvasFace(Direction.UP, new Vec3(0, 0.5, 0), pixels, effects);
        CanvasData stripped = ManaInfusedCanvasTransform.stripGlyphMarks(new CanvasData(List.of(face)));

        assertEquals(1, stripped.faces().size());
        CanvasFace out = stripped.faces().getFirst();
        assertEquals(0xFF00AAFF, out.pixels().getPixel(3, 5));
        assertEquals(10, out.getEffectValue(ManaPixelDetector.MANA_EFFECT_KEY, 3, 5));
        assertNull(out.getEffectLayer(ManaPixelDetector.GLYPH_ID_KEY));
        assertNull(out.getEffectLayer(ManaPixelDetector.SYMBOL_ID_KEY));
    }

    @Test
    void rotateCanvasDataRotatesSideDirectionAndTopPixelsRoundTrip() {
        PixelMatrix sidePixels = new PixelMatrix(16, 16);
        sidePixels.setPixel(2, 4, 0xFF112233);
        int[] sideMana = new int[256];
        sideMana[4 * 16 + 2] = 5;
        CanvasFace northFace = new CanvasFace(Direction.NORTH, new Vec3(0, 0, -0.5),
                sidePixels, new HashMap<>(Map.of(ManaPixelDetector.MANA_EFFECT_KEY, sideMana)));

        PixelMatrix topPixels = new PixelMatrix(16, 16);
        topPixels.setPixel(2, 3, 0xFF445566);
        int[] topMana = new int[256];
        topMana[3 * 16 + 2] = 9;
        CanvasFace topFace = new CanvasFace(Direction.UP, new Vec3(0, 0.5, 0),
                topPixels, new HashMap<>(Map.of(ManaPixelDetector.MANA_EFFECT_KEY, topMana)));

        CanvasData original = new CanvasData(List.of(northFace, topFace));
        CanvasData rotated90 = ManaInfusedCanvasTransform.rotateCanvasData(original, 1);

        assertEquals(Direction.EAST, rotated90.faces().get(0).primaryFace());
        assertEquals(Direction.UP, rotated90.faces().get(1).primaryFace());
        assertNotEquals(0xFF445566, rotated90.faces().get(1).pixels().getPixel(2, 3));

        CanvasData fullTurn = original;
        for (int i = 0; i < 4; i++) {
            fullTurn = ManaInfusedCanvasTransform.rotateCanvasData(fullTurn, 1);
        }
        assertEquals(Direction.NORTH, fullTurn.faces().get(0).primaryFace());
        assertEquals(0xFF112233, fullTurn.faces().get(0).pixels().getPixel(2, 4));
        assertEquals(5, fullTurn.faces().get(0).getEffectValue(ManaPixelDetector.MANA_EFFECT_KEY, 2, 4));
        assertEquals(0xFF445566, fullTurn.faces().get(1).pixels().getPixel(2, 3));
        assertEquals(9, fullTurn.faces().get(1).getEffectValue(ManaPixelDetector.MANA_EFFECT_KEY, 2, 3));
    }

    @Test
    void manaSuppressionDamageMultiplierScalesPerPieceAndCapsAtEightyPercent() {
        assertEquals(1.0F, ModEnchantments.magicDamageMultiplier(0), 1.0E-6F);
        assertEquals(0.8F, ModEnchantments.magicDamageMultiplier(1), 1.0E-6F);
        assertEquals(0.6F, ModEnchantments.magicDamageMultiplier(2), 1.0E-6F);
        assertEquals(0.4F, ModEnchantments.magicDamageMultiplier(3), 1.0E-6F);
        assertEquals(0.2F, ModEnchantments.magicDamageMultiplier(4), 1.0E-6F);
        assertEquals(0.2F, ModEnchantments.magicDamageMultiplier(5), 1.0E-6F);
    }

    @Test
    void ironArmorManaSuppressionCarvingRequirementMatchesOuterCircleEngagingAndEliminate() {
        UUID circleId = UUID.randomUUID();
        UUID engagingId = UUID.randomUUID();
        UUID eliminateId = UUID.randomUUID();
        CanvasGlyph circle = new CanvasGlyph(circleId,
                ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "circle_outer"),
                1.0F, SymbolRole.OUTER_CIRCLE, 0, 1, 1, 1, 0, 1, 0, 1, new int[0], ManaElements.EMPTY);
        CanvasGlyph engaging = new CanvasGlyph(engagingId,
                ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "engaging"),
                1.0F, SymbolRole.PARAMETER_RUNE, 0, 1, 0.2, 0.2, 0.2, 0.4, 0.2, 0.4, new int[0], ManaElements.EMPTY);
        CanvasGlyph eliminate = new CanvasGlyph(eliminateId,
                ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "eliminate"),
                1.0F, SymbolRole.PARAMETER_RUNE, 0, 1, 0.2, 0.2, 0.5, 0.7, 0.5, 0.7, new int[0], ManaElements.EMPTY);

        CanvasDocument matching = new CanvasDocument(1, 1, 1, new int[256], new int[256],
                List.of(circle, engaging, eliminate),
                List.of(new CanvasArrayRecord(circleId, List.of(circleId, engagingId, eliminateId), 0L)));
        assertTrue(CarvingStructureMatcher.matches(
                matching, RuneCarvingMenu.IRON_ARMOR_MANA_SUPPRESSION_REQUIREMENT));

        CanvasDocument incomplete = new CanvasDocument(1, 1, 1, new int[256], new int[256],
                List.of(circle, engaging),
                List.of(new CanvasArrayRecord(circleId, List.of(circleId, engagingId), 0L)));
        assertFalse(CarvingStructureMatcher.matches(
                incomplete, RuneCarvingMenu.IRON_ARMOR_MANA_SUPPRESSION_REQUIREMENT));
    }

    @Test
    void storedCanvasDataImplementsValueEqualityAndTreatsErasedFacesAsEmpty() {
        PixelMatrix pixelsA = new PixelMatrix(16, 16);
        pixelsA.setPixel(4, 6, 0xFF00AAFF);
        int[] manaA = new int[256];
        manaA[6 * 16 + 4] = 10;
        int[] glyphA = new int[256];
        glyphA[6 * 16 + 4] = 99;
        CanvasFace faceA = new CanvasFace(Direction.UP, new Vec3(0, 0.5, 0), pixelsA,
                new HashMap<>(Map.of(
                        ManaPixelDetector.MANA_EFFECT_KEY, manaA,
                        ManaPixelDetector.GLYPH_ID_KEY, glyphA)));

        PixelMatrix pixelsB = new PixelMatrix(16, 16);
        pixelsB.setPixel(4, 6, 0xFF00AAFF);
        int[] manaB = new int[256];
        manaB[6 * 16 + 4] = 10;
        CanvasFace faceB = new CanvasFace(Direction.UP, new Vec3(0, 0.5, 0), pixelsB,
                new HashMap<>(Map.of(ManaPixelDetector.MANA_EFFECT_KEY, manaB)));

        StoredCanvasData storedA = StoredCanvasData.fromCanvasData(new CanvasData(List.of(faceA)));
        StoredCanvasData storedB = StoredCanvasData.fromCanvasData(new CanvasData(List.of(faceB)));
        assertEquals(storedA, storedB);
        assertEquals(storedA.hashCode(), storedB.hashCode());

        // Mutating original pixels must not affect StoredCanvasData
        pixelsA.setPixel(4, 6, 0);
        assertEquals(0xFF00AAFF, storedA.toCanvasData().faces().getFirst().pixels().getPixel(4, 6));

        // Fully erased face must normalize to EMPTY so erased bricks stack with fresh bricks
        CanvasFace erasedFace = new CanvasFace(Direction.UP, new Vec3(0, 0.5, 0),
                new PixelMatrix(16, 16),
                new HashMap<>(Map.of(ManaPixelDetector.MANA_EFFECT_KEY, new int[256])));
        assertTrue(StoredCanvasData.fromCanvasData(new CanvasData(List.of(erasedFace))).isEmpty());
    }
}
