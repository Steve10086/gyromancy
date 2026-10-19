package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.array.spell.SpellArrayConfig;
import com.astune.gyromancy.item.ArrayConfiguratorItem;
import com.astune.gyromancy.registry.ModDataComponents;
import io.netty.buffer.ByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.item.ItemStack;
import net.neoforged.neoforge.network.PacketDistributor;
import net.neoforged.neoforge.network.handling.IPayloadContext;

/** Saves the edited spell array tree back into the item that opened the editor. */
public record SubmitSpellArrayConfigPacket(
        InteractionHand hand,
        int baseRevision,
        SpellArrayConfig config
) implements CustomPacketPayload {
    public static final Type<SubmitSpellArrayConfigPacket> TYPE =
            new Type<>(ResourceLocation.fromNamespaceAndPath(
                    Gyromancy.MODID, "submit_spell_array_config"));

    public static final StreamCodec<ByteBuf, SubmitSpellArrayConfigPacket> STREAM_CODEC =
            StreamCodec.composite(
                    ByteBufCodecs.BOOL,
                    packet -> packet.hand == InteractionHand.OFF_HAND,
                    ByteBufCodecs.INT,
                    SubmitSpellArrayConfigPacket::baseRevision,
                    SpellArrayConfig.STREAM_CODEC,
                    SubmitSpellArrayConfigPacket::config,
                    (offHand, revision, config) -> new SubmitSpellArrayConfigPacket(
                            offHand ? InteractionHand.OFF_HAND : InteractionHand.MAIN_HAND,
                            revision, config));

    public static void handleServer(SubmitSpellArrayConfigPacket packet,
                                    IPayloadContext context) {
        if (!(context.player() instanceof ServerPlayer player)) return;
        context.enqueueWork(() -> applyServer(player, packet));
    }

    private static void applyServer(ServerPlayer player,
                                    SubmitSpellArrayConfigPacket packet) {
        ItemStack stack = player.getItemInHand(packet.hand);
        if (!(stack.getItem() instanceof ArrayConfiguratorItem)) return;

        int revision = stack.getOrDefault(ModDataComponents.SPELL_ARRAY_REVISION.get(), 0);
        if (revision != packet.baseRevision) {
            SpellArrayConfig current = stack.getOrDefault(
                    ModDataComponents.SPELL_ARRAY_CONFIG.get(), SpellArrayConfig.EMPTY);
            PacketDistributor.sendToPlayer(player,
                    new SpellArrayEditorSnapshotPacket(packet.hand, revision, current));
            return;
        }

        stack.set(ModDataComponents.SPELL_ARRAY_CONFIG.get(), packet.config);
        stack.set(ModDataComponents.SPELL_ARRAY_REVISION.get(), revision + 1);
        player.getInventory().setChanged();
        player.inventoryMenu.broadcastChanges();
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
