package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.client.effect.ToolPixelVfxRenderer;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.network.PacketDistributor;
import net.neoforged.neoforge.network.handling.IPayloadContext;

import javax.annotation.Nullable;

/**
 * Broadcasts a 2D pixel-art Tier-1 tool VFX (Earth Pickaxe shockwave, Water Sword rain slash,
 * Wind Boots jump whirlwind) to nearby clients.
 */
public record ToolVfxPacket(int kind, Vec3 startPos, Vec3 endPos, Vec3 normal, Vec3 forward)
        implements CustomPacketPayload {
    public static final int KIND_EARTH_SHOCKWAVE = 0;
    public static final int KIND_WATER_RAIN_SLASH = 1;
    public static final int KIND_WIND_WHIRLWIND = 2;

    public static final Type<ToolVfxPacket> TYPE = new Type<>(
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "tool_vfx"));

    private static final double BROADCAST_RADIUS = 48.0;

    public static final StreamCodec<ByteBuf, ToolVfxPacket> STREAM_CODEC = new StreamCodec<>() {
        @Override
        public ToolVfxPacket decode(ByteBuf buf) {
            int kind = buf.readUnsignedByte();
            Vec3 start = readVec3(buf);
            Vec3 end = readVec3(buf);
            Vec3 normal = readVec3(buf);
            Vec3 forward = readVec3(buf);
            return new ToolVfxPacket(kind, start, end, normal, forward);
        }

        @Override
        public void encode(ByteBuf buf, ToolVfxPacket packet) {
            buf.writeByte(packet.kind());
            writeVec3(buf, packet.startPos());
            writeVec3(buf, packet.endPos());
            writeVec3(buf, packet.normal());
            writeVec3(buf, packet.forward());
        }

        private Vec3 readVec3(ByteBuf buf) {
            return new Vec3(buf.readDouble(), buf.readDouble(), buf.readDouble());
        }

        private void writeVec3(ByteBuf buf, Vec3 v) {
            buf.writeDouble(v.x);
            buf.writeDouble(v.y);
            buf.writeDouble(v.z);
        }
    };

    public static void broadcast(ServerLevel level, @Nullable ServerPlayer exclude,
                                 int kind, Vec3 startPos, Vec3 endPos, Vec3 normal, Vec3 forward) {
        PacketDistributor.sendToPlayersNear(
                level, exclude, startPos.x, startPos.y, startPos.z, BROADCAST_RADIUS,
                new ToolVfxPacket(kind, startPos, endPos, normal, forward));
    }

    public static void handleClient(ToolVfxPacket packet, IPayloadContext context) {
        context.enqueueWork(() -> ToolPixelVfxRenderer.spawnFromPacket(
                packet.kind(), packet.startPos(), packet.endPos(), packet.normal(), packet.forward()));
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
