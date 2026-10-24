package com.astune.gyromancy.network;

import com.astune.gyromancy.api.symbol.SymbolRole;
import io.netty.buffer.ByteBuf;
import io.netty.buffer.Unpooled;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class SyncGlyphPacketTest {
    @Test
    void codecPreservesStructureRelationsAndRoles() {
        SyncGlyphPacket.GlyphData glyph = new SyncGlyphPacket.GlyphData(
                7,
                3,
                SymbolRole.PARAMETER_RUNE,
                ResourceLocation.fromNamespaceAndPath("gyromancy", "arrow"),
                0.8F,
                new BlockPos(1, 2, 3),
                Direction.NORTH,
                new Vec3(1.5, 2.5, 3.5),
                new Vec3(1.0, 0.0, 0.0),
                2.0,
                1.0,
                0.0,
                4.0,
                0.0,
                4.0);
        SyncGlyphPacket packet = new SyncGlyphPacket(List.of(glyph));

        ByteBuf buffer = Unpooled.buffer();
        try {
            SyncGlyphPacket.STREAM_CODEC.encode(buffer, packet);
            SyncGlyphPacket decoded = SyncGlyphPacket.STREAM_CODEC.decode(buffer);
            assertEquals(packet, decoded);
            assertEquals(3, decoded.glyphs().getFirst().parentCircleGlyphId());
            assertEquals(SymbolRole.PARAMETER_RUNE,
                    decoded.glyphs().getFirst().role());
        } finally {
            buffer.release();
        }
    }
}
