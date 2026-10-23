package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.effect.LightSplitEffect;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.network.PacketDistributor;
import net.neoforged.neoforge.network.handling.IPayloadContext;

/**
 * Plays the one-shot {@code gyromancy:light_split} effect where a light sword's
 * fragment drop expires.
 */
public record LightSplitFxPacket(Vec3 position) implements CustomPacketPayload {
    public static final Type<LightSplitFxPacket> TYPE = new Type<>(
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "light_split_fx"));
    private static final double VIEW_RANGE = 64.0;

    public static final StreamCodec<ByteBuf, LightSplitFxPacket> STREAM_CODEC = new StreamCodec<>() {
        @Override
        public LightSplitFxPacket decode(ByteBuf buf) {
            return new LightSplitFxPacket(
                    new Vec3(buf.readDouble(), buf.readDouble(), buf.readDouble()));
        }

        @Override
        public void encode(ByteBuf buf, LightSplitFxPacket packet) {
            buf.writeDouble(packet.position().x);
            buf.writeDouble(packet.position().y);
            buf.writeDouble(packet.position().z);
        }
    };

    /** Sends the notice to every player near the expired drop. */
    public static void broadcast(ServerLevel level, Vec3 position) {
        PacketDistributor.sendToPlayersNear(
                level, null, position.x, position.y, position.z, VIEW_RANGE,
                new LightSplitFxPacket(position));
    }

    public static void handleClient(LightSplitFxPacket packet, IPayloadContext context) {
        context.enqueueWork(() -> LightSplitEffect.onFx(packet.position()));
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
