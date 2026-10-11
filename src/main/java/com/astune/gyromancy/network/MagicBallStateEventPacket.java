package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.entity.ElementBallRenderer;
import com.astune.gyromancy.entity.ball.MagicBallEntity;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.network.PacketDistributor;
import net.neoforged.neoforge.network.handling.IPayloadContext;

/** Sends a state-machine input for an element ball's terminal visual. */
public record MagicBallStateEventPacket(
        int entityId,
        String eventName,
        ResourceLocation effectId,
        Vec3 position,
        float ballSize,
        int color
) implements CustomPacketPayload {
    public static final Type<MagicBallStateEventPacket> TYPE = new Type<>(
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "magic_ball_state_event"));

    public static final StreamCodec<ByteBuf, MagicBallStateEventPacket> STREAM_CODEC = new StreamCodec<>() {
        @Override
        public MagicBallStateEventPacket decode(ByteBuf buf) {
            return new MagicBallStateEventPacket(
                    buf.readInt(),
                    ByteBufCodecs.STRING_UTF8.decode(buf),
                    ResourceLocation.STREAM_CODEC.decode(buf),
                    new Vec3(buf.readDouble(), buf.readDouble(), buf.readDouble()),
                    buf.readFloat(),
                    buf.readInt());
        }

        @Override
        public void encode(ByteBuf buf, MagicBallStateEventPacket packet) {
            buf.writeInt(packet.entityId());
            ByteBufCodecs.STRING_UTF8.encode(buf, packet.eventName());
            ResourceLocation.STREAM_CODEC.encode(buf, packet.effectId());
            buf.writeDouble(packet.position().x);
            buf.writeDouble(packet.position().y);
            buf.writeDouble(packet.position().z);
            buf.writeFloat(packet.ballSize());
            buf.writeInt(packet.color());
        }
    };

    public static void broadcast(MagicBallEntity entity, String eventName,
                                 ResourceLocation effectId, int color) {
        if (entity.level().isClientSide || entity.isRemoved() || eventName == null || eventName.isBlank()) return;
        PacketDistributor.sendToPlayersTrackingEntityAndSelf(entity, new MagicBallStateEventPacket(
                entity.getId(), eventName, effectId, entity.position(), entity.getBallSize(), color));
    }

    public static void handleClient(MagicBallStateEventPacket packet, IPayloadContext context) {
        context.enqueueWork(() -> ElementBallRenderer.onStateEvent(packet));
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
