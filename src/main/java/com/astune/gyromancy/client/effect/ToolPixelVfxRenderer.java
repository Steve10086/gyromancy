package com.astune.gyromancy.client.effect;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.network.ToolVfxPacket;
import com.mojang.blaze3d.vertex.PoseStack;
import com.mojang.blaze3d.vertex.VertexConsumer;
import net.minecraft.client.Minecraft;
import net.minecraft.client.renderer.LightTexture;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.RenderType;
import net.minecraft.client.renderer.texture.OverlayTexture;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.Mth;
import net.minecraft.world.phys.Vec3;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent;
import net.neoforged.neoforge.client.event.RenderLevelStageEvent;
import org.joml.Matrix4f;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.List;

/**
 * Renders 2D pixel-art sprite-strip VFX planes in 3D world space for Tier-1 tools:
 * - Earth Pickaxe skill: 2x2 circular earth-element shockwave from pickaxe head to target block surface
 * - Water Sword rain attack: 2.5-block wide horizontal circular-arc water-ripple slash advancing forward
 * - Wind Boots jump: 3x3 3-arm rotating wind-element whirlwind parallel to boots
 */
@EventBusSubscriber(modid = Gyromancy.MODID, value = Dist.CLIENT)
public final class ToolPixelVfxRenderer {
    private static final int FRAME_COUNT = 6;

    private static final ResourceLocation TEX_EARTH_SHOCKWAVE =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "textures/effect/earth_pickaxe_shockwave.png");
    private static final ResourceLocation TEX_WATER_RAIN_SLASH =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "textures/effect/water_sword_rain_slash.png");
    private static final ResourceLocation TEX_WIND_WHIRLWIND =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "textures/effect/wind_boots_whirlwind.png");

    private static final List<ActiveQuadFx> ACTIVE = new ArrayList<>();

    private record ActiveQuadFx(
            ResourceLocation texture,
            Vec3 startPos,
            Vec3 endPos,
            Vec3 rightAxis,
            Vec3 forwardAxis,
            Vec3 normal,
            float halfWidth,
            float halfHeight,
            long startNanos,
            double durationSec,
            boolean easeOutMotion
    ) {}

    private ToolPixelVfxRenderer() {}

    public static void spawnFromPacket(int kind, Vec3 startPos, Vec3 endPos, Vec3 normal, Vec3 forward) {
        switch (kind) {
            case ToolVfxPacket.KIND_EARTH_SHOCKWAVE -> spawnEarthShockwave(startPos, endPos, normal);
            case ToolVfxPacket.KIND_WATER_RAIN_SLASH -> spawnWaterRainSlash(startPos, forward);
            case ToolVfxPacket.KIND_WIND_WHIRLWIND -> spawnWindWhirlwind(startPos, forward);
            default -> {}
        }
    }

    /** 2x2 circular earth shockwave traveling from pickaxe tip onto the clicked block surface. */
    public static void spawnEarthShockwave(Vec3 fromPickaxe, Vec3 targetSurface, Vec3 faceNormal) {
        Vec3 n = safeNormalize(faceNormal, new Vec3(0, 1, 0));
        Vec3 ref = Math.abs(n.y) < 0.9 ? new Vec3(0, 1, 0) : new Vec3(1, 0, 0);
        Vec3 right = safeNormalize(n.cross(ref), new Vec3(1, 0, 0));
        Vec3 forward = safeNormalize(right.cross(n), new Vec3(0, 0, 1));
        Vec3 end = targetSurface.add(n.scale(0.08));
        // Start slightly off the pickaxe side toward the surface so it visibly impacts the face
        Vec3 start = fromPickaxe.lerp(end, 0.45);
        addFx(new ActiveQuadFx(
                TEX_EARTH_SHOCKWAVE, start, end, right, forward, n,
                1.0F, 1.0F, System.nanoTime(), 0.36, true));
    }

    /** 2.5-block wide horizontal water-ripple slash advancing forward parallel to the ground. */
    public static void spawnWaterRainSlash(Vec3 origin, Vec3 horizForward) {
        Vec3 fwd = safeNormalize(new Vec3(horizForward.x, 0.0, horizForward.z), new Vec3(0, 0, 1));
        Vec3 up = new Vec3(0, 1, 0);
        Vec3 right = safeNormalize(fwd.cross(up), new Vec3(1, 0, 0));
        Vec3 start = origin.add(fwd.scale(0.85));
        Vec3 end = origin.add(fwd.scale(2.35));
        // 48x32 aspect -> 2.5 blocks wide (halfW = 1.25) x 1.67 blocks deep (halfH = 0.833)
        addFx(new ActiveQuadFx(
                TEX_WATER_RAIN_SLASH, start, end, right, fwd, up,
                1.25F, 0.833F, System.nanoTime(), 0.34, true));
    }

    /** 3x3 3-arm rotating wind whirlwind parallel to the player's boots. */
    public static void spawnWindWhirlwind(Vec3 feetPos, Vec3 horizForward) {
        Vec3 fwd = safeNormalize(new Vec3(horizForward.x, 0.0, horizForward.z), new Vec3(0, 0, 1));
        Vec3 up = new Vec3(0, 1, 0);
        Vec3 right = safeNormalize(fwd.cross(up), new Vec3(1, 0, 0));
        Vec3 pos = feetPos.add(0, 0.22, 0);
        addFx(new ActiveQuadFx(
                TEX_WIND_WHIRLWIND, pos, pos, right, fwd, up,
                1.5F, 1.5F, System.nanoTime(), 0.36, false));
    }

    private static void addFx(ActiveQuadFx fx) {
        synchronized (ACTIVE) {
            if (ACTIVE.size() >= 64) {
                ACTIVE.remove(0);
            }
            ACTIVE.add(fx);
        }
    }

    @SubscribeEvent
    static void onLogout(ClientPlayerNetworkEvent.LoggingOut event) {
        synchronized (ACTIVE) {
            ACTIVE.clear();
        }
    }

    @SubscribeEvent
    static void onRenderLevelStage(RenderLevelStageEvent event) {
        if (event.getStage() != RenderLevelStageEvent.Stage.AFTER_PARTICLES) return;
        List<ActiveQuadFx> snapshot;
        long now = System.nanoTime();
        synchronized (ACTIVE) {
            if (ACTIVE.isEmpty()) return;
            Iterator<ActiveQuadFx> it = ACTIVE.iterator();
            while (it.hasNext()) {
                ActiveQuadFx fx = it.next();
                if ((now - fx.startNanos()) / 1e9 >= fx.durationSec()) {
                    it.remove();
                }
            }
            if (ACTIVE.isEmpty()) return;
            snapshot = new ArrayList<>(ACTIVE);
        }

        Minecraft mc = Minecraft.getInstance();
        Vec3 camPos = event.getCamera().getPosition();
        PoseStack poseStack = event.getPoseStack();
        MultiBufferSource.BufferSource buffers = mc.renderBuffers().bufferSource();

        poseStack.pushPose();
        poseStack.translate(-camPos.x, -camPos.y, -camPos.z);
        Matrix4f mat = poseStack.last().pose();

        for (ActiveQuadFx fx : snapshot) {
            double progress = Mth.clamp((now - fx.startNanos()) / 1e9 / fx.durationSec(), 0.0, 0.9999);
            int frame = Mth.clamp((int) (progress * FRAME_COUNT), 0, FRAME_COUNT - 1);
            float v0 = frame / (float) FRAME_COUNT;
            float v1 = (frame + 1) / (float) FRAME_COUNT;

            double moveT = fx.easeOutMotion() ? (1.0 - (1.0 - progress) * (1.0 - progress)) : progress;
            Vec3 center = fx.startPos().lerp(fx.endPos(), moveT);

            // Quad corners in world space:
            // Texture top (v0) maps to +forwardAxis, texture bottom (v1) maps to -forwardAxis
            Vec3 rx = fx.rightAxis().scale(fx.halfWidth());
            Vec3 fy = fx.forwardAxis().scale(fx.halfHeight());

            Vec3 pTL = center.subtract(rx).add(fy);
            Vec3 pTR = center.add(rx).add(fy);
            Vec3 pBR = center.add(rx).subtract(fy);
            Vec3 pBL = center.subtract(rx).subtract(fy);

            float nx = (float) fx.normal().x;
            float ny = (float) fx.normal().y;
            float nz = (float) fx.normal().z;

            VertexConsumer vc = buffers.getBuffer(RenderType.entityTranslucent(fx.texture()));
            // Front face
            emitVertex(vc, mat, pTL, 0.0F, v0, nx, ny, nz);
            emitVertex(vc, mat, pTR, 1.0F, v0, nx, ny, nz);
            emitVertex(vc, mat, pBR, 1.0F, v1, nx, ny, nz);
            emitVertex(vc, mat, pBL, 0.0F, v1, nx, ny, nz);
            // Back face (double-sided so visible from both above and below!)
            emitVertex(vc, mat, pTL, 0.0F, v0, -nx, -ny, -nz);
            emitVertex(vc, mat, pBL, 0.0F, v1, -nx, -ny, -nz);
            emitVertex(vc, mat, pBR, 1.0F, v1, -nx, -ny, -nz);
            emitVertex(vc, mat, pTR, 1.0F, v0, -nx, -ny, -nz);
        }

        buffers.endBatch();
        poseStack.popPose();
    }

    private static void emitVertex(VertexConsumer vc, Matrix4f mat, Vec3 pos,
                                   float u, float v, float nx, float ny, float nz) {
        vc.addVertex(mat, (float) pos.x, (float) pos.y, (float) pos.z)
                .setColor(255, 255, 255, 255)
                .setUv(u, v)
                .setOverlay(OverlayTexture.NO_OVERLAY)
                .setLight(LightTexture.FULL_BRIGHT)
                .setNormal(nx, ny, nz);
    }

    private static Vec3 safeNormalize(Vec3 v, Vec3 fallback) {
        double lenSq = v.lengthSqr();
        if (lenSq < 1.0E-8) return fallback;
        return v.scale(1.0 / Math.sqrt(lenSq));
    }
}
