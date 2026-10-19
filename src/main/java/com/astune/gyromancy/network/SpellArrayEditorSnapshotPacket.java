package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.array.spell.SpellArrayConfig;
import com.astune.gyromancy.client.spell.SpellArrayEditorScreen;
import io.netty.buffer.ByteBuf;
import net.minecraft.client.Minecraft;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;
import net.minecraft.network.protocol.common.custom.CustomPacketPayload;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.InteractionHand;
import net.neoforged.neoforge.network.handling.IPayloadContext;

/** Opens the spell array tree editor from an authoritative config snapshot. */
public record SpellArrayEditorSnapshotPacket(
        InteractionHand hand,
        int revision,
        SpellArrayConfig config
) implements CustomPacketPayload {
    public static final Type<SpellArrayEditorSnapshotPacket> TYPE =
            new Type<>(ResourceLocation.fromNamespaceAndPath(
                    Gyromancy.MODID, "spell_array_editor_snapshot"));

    public static final StreamCodec<ByteBuf, SpellArrayEditorSnapshotPacket> STREAM_CODEC =
            StreamCodec.composite(
                    ByteBufCodecs.BOOL,
                    packet -> packet.hand == InteractionHand.OFF_HAND,
                    ByteBufCodecs.INT,
                    SpellArrayEditorSnapshotPacket::revision,
                    SpellArrayConfig.STREAM_CODEC,
                    SpellArrayEditorSnapshotPacket::config,
                    (offHand, revision, config) -> new SpellArrayEditorSnapshotPacket(
                            offHand ? InteractionHand.OFF_HAND : InteractionHand.MAIN_HAND,
                            revision, config));

    public static void handleClient(SpellArrayEditorSnapshotPacket packet,
                                    IPayloadContext context) {
        context.enqueueWork(() -> Minecraft.getInstance().setScreen(
                new SpellArrayEditorScreen(packet.hand, packet.revision, packet.config)));
    }

    @Override
    public Type<? extends CustomPacketPayload> type() {
        return TYPE;
    }
}
