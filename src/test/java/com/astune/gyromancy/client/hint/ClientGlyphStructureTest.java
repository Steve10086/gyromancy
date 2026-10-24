package com.astune.gyromancy.client.hint;

import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.hint.SyntaxModel;
import com.astune.gyromancy.compile.operator.FireProjectileOp;
import com.astune.gyromancy.network.SyncGlyphPacket.GlyphData;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Optional;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ClientGlyphStructureTest {
    private static final BlockPos POS = new BlockPos(0, 64, 0);
    private static final Vec3 ZERO = Vec3.ZERO;

    @AfterEach
    void clearStructure() {
        ClientGlyphStructure.clear();
    }

    @Test
    void decodesServerParentRelationsAndCompilesTheTemporaryModel() {
        ClientGlyphStructure.replace(List.of(
                glyph(1, 0, SymbolRole.OUTER_CIRCLE, "circle_outer"),
                glyph(2, 1, SymbolRole.CENTER_SYMBOL, "fire"),
                glyph(3, 1, SymbolRole.PARAMETER_RUNE, "arrow")));

        Optional<SyntaxModel.Hover> hover = ClientGlyphStructure.hintForGlyph(2);

        assertTrue(hover.isPresent());
        assertEquals(FireProjectileOp.ID, hover.get().runtimeOp().id());
        assertEquals(2, hover.get().inputs().size());
    }

    @Test
    void glyphWithoutAParentStructureHasNoHint() {
        ClientGlyphStructure.replace(List.of(
                glyph(2, 0, SymbolRole.CENTER_SYMBOL, "fire")));

        assertTrue(ClientGlyphStructure.hintForGlyph(2).isEmpty());
    }

    private static GlyphData glyph(
            int glyphId, int parentId, SymbolRole role, String symbol) {
        return new GlyphData(
                glyphId,
                parentId,
                role,
                ResourceLocation.fromNamespaceAndPath("gyromancy", symbol),
                0.9F,
                POS,
                Direction.NORTH,
                Vec3.atCenterOf(POS),
                ZERO,
                2.0,
                1.0,
                -2.0,
                2.0,
                -2.0,
                2.0);
    }
}
