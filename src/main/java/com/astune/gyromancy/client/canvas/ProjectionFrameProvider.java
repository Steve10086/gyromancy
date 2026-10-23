package com.astune.gyromancy.client.canvas;

import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.entity.projection.ProjectionSurfaceEntity;
import com.astune.gyromancy.entity.projection.WandProjectionEntity;
import com.astune.gyromancy.entity.projection.WandProjectionPose;
import net.minecraft.client.Minecraft;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.phys.Vec3;

/**
 * Single frame-rate pose entry for every projection surface.
 *
 * <p>Only the local player's caster-bound projection is predicted from the
 * current render pose; every other projection uses its synchronized surface
 * frame. Renderers must not query the surface pose through separate paths.</p>
 */
public final class ProjectionFrameProvider {
    private ProjectionFrameProvider() {}

    public static SurfaceFrame frame(ProjectionSurfaceEntity projection, float partialTick) {
        if (!(projection instanceof WandProjectionEntity wandProjection)) {
            return projection.renderSurfaceFrame(partialTick);
        }
        Minecraft minecraft = Minecraft.getInstance();
        Player player = minecraft.player;
        if (player == null || wandProjection.owner() == null
                || !wandProjection.owner().equals(player.getUUID())) {
            return projection.renderSurfaceFrame(partialTick);
        }

        Vec3 view = player.getViewVector(partialTick).normalize();
        Vec3 center = WandProjectionPose.targetCenter(
                player.getEyePosition(partialTick), view,
                wandProjection.projectionOffset(), player.getViewYRot(partialTick),
                wandProjection.mirrorsWandOffset());
        return projection.renderSurfaceFrameAt(partialTick, center, view);
    }
}
