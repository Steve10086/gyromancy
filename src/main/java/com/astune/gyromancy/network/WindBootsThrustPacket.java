package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.item.Tier1EquipmentEvents;
import com.astune.gyromancy.item.WindBootsItem;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.util.Mth;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.network.handling.IPayloadContext;

/** Client-to-server notification of Wind Boots mid-air thrust state and lean pitch. */
public record WindBootsThrustPacket(boolean thrusting, float leanPitch) implements CustomPacketPayload {
    public static final Type<WindBootsThrustPacket> TYPE = new Type<>(
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "wind_boots_thrust"));

    public static final StreamCodec<ByteBuf, WindBootsThrustPacket> STREAM_CODEC = StreamCodec.composite(
            ByteBufCodecs.BOOL, WindBootsThrustPacket::thrusting,
            ByteBufCodecs.FLOAT, WindBootsThrustPacket::leanPitch,
            WindBootsThrustPacket::new);

    public static void handleServer(WindBootsThrustPacket packet, IPayloadContext context) {
        if (!(context.player() instanceof ServerPlayer player)) return;
        context.enqueueWork(() -> applyServer(player, packet));
    }

    private static void applyServer(ServerPlayer player, WindBootsThrustPacket packet) {
        if (!packet.thrusting()) {
            Tier1EquipmentEvents.updateWindBootsFlight(player, false, 0.0F);
            return;
        }
        ItemStack boots = player.getItemBySlot(EquipmentSlot.FEET);
        if (!(boots.getItem() instanceof WindBootsItem)
                || player.onGround()
                || player.getAbilities().flying
                || player.isFallFlying()
                || player.isPassenger()
                || WindBootsItem.getEnergy(boots) <= 0) {
            Tier1EquipmentEvents.updateWindBootsFlight(player, false, 0.0F);
            return;
        }

        Vec3 nextVelocity = WindBootsItem.applyThrust(
                player.getDeltaMovement(), player.getUpVector(1.0F));
        player.setDeltaMovement(nextVelocity);
        player.hurtMarked = true;

        float pitch = Mth.clamp(packet.leanPitch(), -90.0F, 90.0F);
        Tier1EquipmentEvents.updateWindBootsFlight(player, true, pitch);
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
