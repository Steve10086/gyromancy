package com.astune.gyromancy.client.canvas;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasEntity;
import com.astune.gyromancy.entity.projection.ProjectionCanvasEntity;
import com.astune.gyromancy.entity.projection.WandProjectionEntity;
import com.astune.gyromancy.network.CanvasSnapshotPacket;
import net.minecraft.client.Minecraft;
import net.minecraft.resources.ResourceLocation;
import net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent;
import net.neoforged.neoforge.event.entity.EntityLeaveLevelEvent;
import net.neoforged.neoforge.event.level.LevelEvent;

import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/** Client-only cache for entity rasters, which are too large for synched data. */
public final class CanvasClientState {
    private static final ResourceLocation DEBUG_ARRAY_MATERIAL =
            ResourceLocation.fromNamespaceAndPath(
                    Gyromancy.MODID, "textures/array/debug_array.png");
    private static final Map<Integer, Snapshot> SNAPSHOTS = new ConcurrentHashMap<>();

    private CanvasClientState() {}

    public static void accept(CanvasSnapshotPacket packet) {
        SNAPSHOTS.compute(packet.entityId(), (entityId, previous) -> {
            if (previous != null
                    && previous.revision == packet.revision()
                    && previous.document.equals(packet.document())) {
                return previous;
            }
            if (previous != null) previous.close();
            return new Snapshot(entityId, packet.revision(), packet.document());
        });
        applyToEntity(packet);
        if (packet.openEditor()) {
            Minecraft.getInstance().setScreen(
                    new CanvasEditorScreen(packet.entityId(), packet.revision(), packet.document()));
        }
    }

    /**
     * The raster is not part of synched entity data, so the client entity is
     * kept in step with the snapshot. Creative pick-block reads the document
     * straight from that entity.
     */
    private static void applyToEntity(CanvasSnapshotPacket packet) {
        if (Minecraft.getInstance().level == null) return;
        if (Minecraft.getInstance().level.getEntity(packet.entityId())
                instanceof CanvasEntity canvas) {
            canvas.replaceDocument(packet.document(), false);
        }
    }

    public static CanvasDocument document(int entityId) {
        Snapshot snapshot = SNAPSHOTS.get(entityId);
        return snapshot == null ? null : snapshot.document();
    }

    public static ResourceLocation textureLocation(CanvasEntity entity) {
        if (entity instanceof WandProjectionEntity projection
                && projection.usesDebugArrayMaterial()) {
            return DEBUG_ARRAY_MATERIAL;
        }
        if (entity instanceof ProjectionCanvasEntity projection
                && projection.usesAlphaMaskMaterial()) {
            return DEBUG_ARRAY_MATERIAL;
        }
        Snapshot snapshot = SNAPSHOTS.get(entity.getId());
        return snapshot == null ? null : snapshot.textureLocation(
                entity.textureMode().transparent());
    }

    public static void onEntityLeave(EntityLeaveLevelEvent event) {
        if (event.getLevel().isClientSide()
                && event.getEntity() instanceof CanvasEntity canvas) {
            remove(canvas.getId());
        }
    }

    public static void onLogout(ClientPlayerNetworkEvent.LoggingOut event) {
        clear();
        CanvasTooltipTextureCache.clear();
    }

    /** Releases dimension-local snapshots before Minecraft swaps client levels. */
    public static void onLevelUnload(LevelEvent.Unload event) {
        if (!event.getLevel().isClientSide()) return;
        clear();
        CanvasTooltipTextureCache.clear();
    }

    private static void remove(int entityId) {
        Snapshot snapshot = SNAPSHOTS.remove(entityId);
        if (snapshot != null) snapshot.close();
    }

    private static void clear() {
        SNAPSHOTS.values().forEach(Snapshot::close);
        SNAPSHOTS.clear();
    }

    private static final class Snapshot implements AutoCloseable {
        private final int entityId;
        private final int revision;
        private final CanvasDocument document;
        private CanvasDynamicTexture texture;
        private boolean transparentTexture;

        private Snapshot(int entityId, int revision, CanvasDocument document) {
            this.entityId = entityId;
            this.revision = revision;
            this.document = document;
        }

        private ResourceLocation textureLocation(boolean transparent) {
            if (texture == null || transparentTexture != transparent) {
                if (texture != null) texture.close();
                if (transparent) {
                    texture = CanvasDynamicTexture.createOverlay(
                            "entity/" + entityId,
                            document.resolutionWidth(),
                            document.resolutionHeight(),
                            document.colors(),
                            true);
                } else {
                    texture = CanvasDynamicTexture.create(
                            "entity/" + entityId,
                            document,
                            true);
                }
                transparentTexture = transparent;
            }
            return texture.location();
        }

        private CanvasDocument document() {
            return document;
        }

        @Override
        public void close() {
            if (texture != null) {
                texture.close();
                texture = null;
            }
        }
    }
}
