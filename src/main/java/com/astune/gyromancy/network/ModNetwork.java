package com.astune.gyromancy.network;

import com.astune.gyromancy.Gyromancy;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.network.event.RegisterPayloadHandlersEvent;
import net.neoforged.neoforge.network.registration.PayloadRegistrar;
import net.neoforged.fml.common.EventBusSubscriber;

@EventBusSubscriber(modid = Gyromancy.MODID)
public final class ModNetwork {

    private ModNetwork() {}

    @SubscribeEvent
    static void register(final RegisterPayloadHandlersEvent event) {
        final PayloadRegistrar registrar = event.registrar(Gyromancy.MODID).versioned("1");

        registrar.playToClient(
                SyncDebugElementPacket.TYPE,
                SyncDebugElementPacket.STREAM_CODEC,
                SyncDebugElementPacket::handleClient
        );

        registrar.playToClient(
                SyncElementVisionPacket.TYPE,
                SyncElementVisionPacket.STREAM_CODEC,
                SyncElementVisionPacket::handleClient
        );

        registrar.playToClient(
                SyncGlyphPacket.TYPE,
                SyncGlyphPacket.STREAM_CODEC,
                SyncGlyphPacket::handleClient
        );

        registrar.playToClient(
                SyncArrayPacket.TYPE,
                SyncArrayPacket.STREAM_CODEC,
                SyncArrayPacket::handleClient
        );

        registrar.playToClient(
                CanvasSnapshotPacket.TYPE,
                CanvasSnapshotPacket.STREAM_CODEC,
                CanvasSnapshotPacket::handleClient
        );

        registrar.playToServer(
                SubmitCanvasEditPacket.TYPE,
                SubmitCanvasEditPacket.STREAM_CODEC,
                SubmitCanvasEditPacket::handleServer
        );

        registrar.playToServer(
                FinishCanvasEditPacket.TYPE,
                FinishCanvasEditPacket.STREAM_CODEC,
                FinishCanvasEditPacket::handleServer
        );

        registrar.playToServer(
                SubmitCanvasInventoryPacket.TYPE,
                SubmitCanvasInventoryPacket.STREAM_CODEC,
                SubmitCanvasInventoryPacket::handleServer
        );

        registrar.playToClient(
                StampEditorSnapshotPacket.TYPE,
                StampEditorSnapshotPacket.STREAM_CODEC,
                StampEditorSnapshotPacket::handleClient
        );

        registrar.playToClient(
                SpellArrayEditorSnapshotPacket.TYPE,
                SpellArrayEditorSnapshotPacket.STREAM_CODEC,
                SpellArrayEditorSnapshotPacket::handleClient
        );

        registrar.playToServer(
                SubmitSpellArrayConfigPacket.TYPE,
                SubmitSpellArrayConfigPacket.STREAM_CODEC,
                SubmitSpellArrayConfigPacket::handleServer
        );

        registrar.playToServer(
                SubmitStampCarvingPacket.TYPE,
                SubmitStampCarvingPacket.STREAM_CODEC,
                SubmitStampCarvingPacket::handleServer
        );

        registrar.playToServer(
                SubmitRuneCarvingPacket.TYPE,
                SubmitRuneCarvingPacket.STREAM_CODEC,
                SubmitRuneCarvingPacket::handleServer
        );

        registrar.playToServer(
                CompassRadiusPacket.TYPE,
                CompassRadiusPacket.STREAM_CODEC,
                CompassRadiusPacket::handleServer
        );

        registrar.playToServer(
                UpdateCanvasToolSettingsPacket.TYPE,
                UpdateCanvasToolSettingsPacket.STREAM_CODEC,
                UpdateCanvasToolSettingsPacket::handleServer
        );

        registrar.playToClient(
                CrystalSpawnFxPacket.TYPE,
                CrystalSpawnFxPacket.STREAM_CODEC,
                CrystalSpawnFxPacket::handleClient
        );

        registrar.playToClient(
                CrystalGrowthPacket.TYPE,
                CrystalGrowthPacket.STREAM_CODEC,
                CrystalGrowthPacket::handleClient
        );

        registrar.playToClient(
                InstantSpellFxPacket.TYPE,
                InstantSpellFxPacket.STREAM_CODEC,
                InstantSpellFxPacket::handleClient
        );

        registrar.playToClient(
                LightSplitFxPacket.TYPE,
                LightSplitFxPacket.STREAM_CODEC,
                LightSplitFxPacket::handleClient
        );

        registrar.playToClient(
                FireballStateEventPacket.TYPE,
                FireballStateEventPacket.STREAM_CODEC,
                FireballStateEventPacket::handleClient
        );

        registrar.playToClient(
                MagicBallStateEventPacket.TYPE,
                MagicBallStateEventPacket.STREAM_CODEC,
                MagicBallStateEventPacket::handleClient
        );

        registrar.playToServer(
                WindBootsThrustPacket.TYPE,
                WindBootsThrustPacket.STREAM_CODEC,
                WindBootsThrustPacket::handleServer
        );

        registrar.playToClient(
                SyncWindBootsPosePacket.TYPE,
                SyncWindBootsPosePacket.STREAM_CODEC,
                SyncWindBootsPosePacket::handleClient
        );

        registrar.playToClient(
                ToolVfxPacket.TYPE,
                ToolVfxPacket.STREAM_CODEC,
                ToolVfxPacket::handleClient
        );
    }
}
