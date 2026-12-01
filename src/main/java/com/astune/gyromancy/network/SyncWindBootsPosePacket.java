package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.WindBootsPose;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.neoforged.neoforge.network.handling.IPayloadContext;

/** Server-to-client synchronization of a player's Wind Boots flying pose. */
public record SyncWindBootsPosePacket(int entityId, boolean flying, float leanPitch) implements CustomPacketPayload {
    public static final Type<SyncWindBootsPosePacket> TYPE = new Type<>(
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "sync_wind_boots_pose"));

    public static final StreamCodec<ByteBuf, SyncWindBootsPosePacket> STREAM_CODEC = StreamCodec.composite(
            ByteBufCodecs.VAR_INT, SyncWindBootsPosePacket::entityId,
            ByteBufCodecs.BOOL, SyncWindBootsPosePacket::flying,
            ByteBufCodecs.FLOAT, SyncWindBootsPosePacket::leanPitch,
            SyncWindBootsPosePacket::new);

    public static void handleClient(SyncWindBootsPosePacket packet, IPayloadContext context) {
        context.enqueueWork(() -> WindBootsPose.setRemote(packet.entityId(), packet.flying(), packet.leanPitch()));
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
