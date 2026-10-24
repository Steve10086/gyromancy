package com.astune.gyromancy.network;

import io.netty.buffer.ByteBuf;
import io.netty.buffer.Unpooled;
import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;

class SyncElementVisionPacketTest {

    @Test
    void codecPreservesLodEntriesAndCounts() {
        byte[] counts = new byte[9];
        counts[2] = 20;
        counts[8] = 3;
        SyncElementVisionPacket packet = new SyncElementVisionPacket(
                new BlockPos(10, -20, 30),
                42,
                20,
                16,
                List.of(new SyncElementVisionPacket.Entry(
                        (short) -3, (short) 7, (short) 11, 3, counts)));

        ByteBuf buffer = Unpooled.buffer();
        try {
            SyncElementVisionPacket.STREAM_CODEC.encode(buffer, packet);
            SyncElementVisionPacket decoded =
                    SyncElementVisionPacket.STREAM_CODEC.decode(buffer);
            assertEquals(packet.origin(), decoded.origin());
            assertEquals(42, decoded.revision());
            assertEquals(20, decoded.targetPerCell());
            assertEquals(16, decoded.nearDistance());
            assertEquals(1, decoded.entries().size());
            assertEquals(3, decoded.entries().getFirst().lodSize());
            assertEquals((short) -3, decoded.entries().getFirst().dx());
            assertArrayEquals(counts, decoded.entries().getFirst().counts());
        } finally {
            buffer.release();
        }
    }
}
