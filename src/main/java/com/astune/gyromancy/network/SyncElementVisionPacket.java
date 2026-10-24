package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.client.vision.ElementVisionClientState;
import io.netty.buffer.ByteBuf;
import net.minecraft.core.BlockPos;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.neoforged.neoforge.network.handling.IPayloadContext;

import java.util.ArrayList;
import java.util.List;

public record SyncElementVisionPacket(
        BlockPos origin,
        int revision,
        int targetPerCell,
        int nearDistance,
        List<Entry> entries
) implements CustomPacketPayload {

    public static final Type<SyncElementVisionPacket> TYPE =
            new Type<>(ResourceLocation.fromNamespaceAndPath(
                    Gyromancy.MODID, "sync_element_vision"));

    public static final StreamCodec<ByteBuf, SyncElementVisionPacket> STREAM_CODEC =
            new StreamCodec<>() {
                @Override
                public SyncElementVisionPacket decode(ByteBuf buf) {
                    BlockPos origin = BlockPos.STREAM_CODEC.decode(buf);
                    int revision = buf.readInt();
                    int targetPerCell = buf.readUnsignedByte();
                    int nearDistance = buf.readUnsignedByte();
                    int count = Math.max(0, Math.min(buf.readInt(), 65536));
                    List<Entry> entries = new ArrayList<>(count);
                    for (int i = 0; i < count; i++) {
                        short dx = buf.readShort();
                        short dy = buf.readShort();
                        short dz = buf.readShort();
                        int lodSize = buf.readUnsignedByte();
                        byte[] counts = new byte[ElementType.COUNT];
                        buf.readBytes(counts);
                        entries.add(new Entry(dx, dy, dz, lodSize, counts));
                    }
                    return new SyncElementVisionPacket(
                            origin, revision, targetPerCell, nearDistance, List.copyOf(entries));
                }

                @Override
                public void encode(ByteBuf buf, SyncElementVisionPacket packet) {
                    BlockPos.STREAM_CODEC.encode(buf, packet.origin);
                    buf.writeInt(packet.revision);
                    buf.writeByte(packet.targetPerCell);
                    buf.writeByte(packet.nearDistance);
                    buf.writeInt(packet.entries.size());
                    for (Entry entry : packet.entries) {
                        buf.writeShort(entry.dx());
                        buf.writeShort(entry.dy());
                        buf.writeShort(entry.dz());
                        buf.writeByte(entry.lodSize());
                        buf.writeBytes(entry.counts());
                    }
                }
            };

    public SyncElementVisionPacket {
        entries = List.copyOf(entries);
        for (Entry entry : entries) {
            if (entry.counts().length != ElementType.COUNT) {
                throw new IllegalArgumentException("Element vision entry must contain nine counts");
            }
        }
    }

    public static void handleClient(SyncElementVisionPacket packet, IPayloadContext ctx) {
        ctx.enqueueWork(() -> ElementVisionClientState.accept(packet));
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }

    public record Entry(short dx, short dy, short dz, int lodSize, byte[] counts) {
        public Entry {
            counts = counts.clone();
            if (lodSize != 1 && lodSize != 3 && lodSize != 5) {
                lodSize = 1;
            }
        }
    }
}
