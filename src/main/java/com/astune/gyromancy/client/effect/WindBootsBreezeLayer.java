package com.astune.gyromancy.client.effect;

import com.astune.gyromancy.client.WindBootsPose;
import com.mojang.blaze3d.vertex.PoseStack;
import com.mojang.blaze3d.vertex.VertexConsumer;
import net.minecraft.client.model.PlayerModel;
import net.minecraft.client.player.AbstractClientPlayer;
import net.minecraft.client.renderer.LightTexture;
import net.minecraft.client.renderer.MultiBufferSource;
import net.minecraft.client.renderer.RenderType;
import net.minecraft.client.renderer.entity.RenderLayerParent;
import net.minecraft.client.renderer.entity.layers.RenderLayer;
import net.minecraft.client.renderer.texture.OverlayTexture;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.util.Mth;
import org.joml.Matrix4f;

/**
 * Renders vanilla Breeze swirling wind texture around players while continuously
 * flying with Wind Boots. Because this RenderLayer runs after LivingEntityRenderer's
 * setupRotations (which tilts the player by WindBootsPose.leanFor), the local Y axis
 * automatically stays 100% aligned with the player's current head-up thrust direction.
 */
public final class WindBootsBreezeLayer
        extends RenderLayer<AbstractClientPlayer, PlayerModel<AbstractClientPlayer>> {

    private static final ResourceLocation BREEZE_WIND_TEXTURE =
            ResourceLocation.withDefaultNamespace("textures/entity/breeze/breeze_wind.png");

    private static final int SIDES = 10;

    public WindBootsBreezeLayer(
            RenderLayerParent<AbstractClientPlayer, PlayerModel<AbstractClientPlayer>> parent) {
        super(parent);
    }

    @Override
    public void render(PoseStack poseStack, MultiBufferSource bufferSource, int packedLight,
                       AbstractClientPlayer player, float limbSwing, float limbSwingAmount,
                       float partialTick, float ageInTicks, float netHeadYaw, float headPitch) {
        if (!WindBootsPose.isFlying(player) || player.isInvisible()) return;

        float time = player.tickCount + partialTick;
        float uScroll = (time * 0.03F) % 1.0F;
        VertexConsumer vc = bufferSource.getBuffer(
                RenderType.breezeWind(BREEZE_WIND_TEXTURE, uScroll, 0.0F));

        poseStack.pushPose();
        // In player model space, Y=0.0 is shoulder/neck and Y=1.5 is boots (Y increases downward).
        // Render two coaxial tapered Breeze wind bands aligned with the player's head-up axis!
        Matrix4f mat = poseStack.last().pose();
        emitTaperedBand(vc, mat, 0.02F, 0.88F, 0.82F, 0.62F, 0.0F, 0.55F, 255);
        emitTaperedBand(vc, mat, 0.68F, 1.56F, 0.64F, 0.38F, 0.35F, 0.95F, 240);
        poseStack.popPose();
    }

    private static void emitTaperedBand(VertexConsumer vc, Matrix4f mat,
                                        float yTop, float yBot,
                                        float rTop, float rBot,
                                        float vTop, float vBot, int alpha) {
        for (int i = 0; i < SIDES; i++) {
            float a0 = (i / (float) SIDES) * Mth.TWO_PI;
            float a1 = ((i + 1) / (float) SIDES) * Mth.TWO_PI;
            float c0 = Mth.cos(a0), s0 = Mth.sin(a0);
            float c1 = Mth.cos(a1), s1 = Mth.sin(a1);
            float u0 = i / (float) SIDES;
            float u1 = (i + 1) / (float) SIDES;

            // Outer face
            put(vc, mat, c0 * rTop, yTop, s0 * rTop, u0, vTop, c0, 0.0F, s0, alpha);
            put(vc, mat, c1 * rTop, yTop, s1 * rTop, u1, vTop, c1, 0.0F, s1, alpha);
            put(vc, mat, c1 * rBot, yBot, s1 * rBot, u1, vBot, c1, 0.0F, s1, alpha);
            put(vc, mat, c0 * rBot, yBot, s0 * rBot, u0, vBot, c0, 0.0F, s0, alpha);

            // Inner face (visible from all angles)
            put(vc, mat, c0 * rTop, yTop, s0 * rTop, u0, vTop, -c0, 0.0F, -s0, alpha);
            put(vc, mat, c0 * rBot, yBot, s0 * rBot, u0, vBot, -c0, 0.0F, -s0, alpha);
            put(vc, mat, c1 * rBot, yBot, s1 * rBot, u1, vBot, -c1, 0.0F, -s1, alpha);
            put(vc, mat, c1 * rTop, yTop, s1 * rTop, u1, vTop, -c1, 0.0F, -s1, alpha);
        }
    }

    private static void put(VertexConsumer vc, Matrix4f mat, float x, float y, float z,
                            float u, float v, float nx, float ny, float nz, int alpha) {
        vc.addVertex(mat, x, y, z)
                .setColor(255, 255, 255, alpha)
                .setUv(u, v)
                .setOverlay(OverlayTexture.NO_OVERLAY)
                .setLight(LightTexture.FULL_BRIGHT)
                .setNormal(nx, ny, nz);
    }
}
