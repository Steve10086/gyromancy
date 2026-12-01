package com.astune.gyromancy.mixin;

import com.astune.gyromancy.client.WindBootsPose;
import com.mojang.blaze3d.vertex.PoseStack;
import com.mojang.math.Axis;
import net.minecraft.client.renderer.entity.LivingEntityRenderer;
import net.minecraft.world.entity.LivingEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/** Leans the standing body toward the wind boots thrust direction (pivot at mid-height). */
@Mixin(LivingEntityRenderer.class)
public abstract class LivingEntityRendererMixin {
    @Inject(method = "setupRotations", at = @At("TAIL"), require = 0)
    private void gyromancy$windBootsLean(LivingEntity entity, PoseStack poseStack, float bob,
                                         float bodyYaw, float partialTick, float scale,
                                         CallbackInfo ci) {
        float lean = WindBootsPose.leanFor(entity, partialTick);
        if (lean == 0.0F) return;
        float pivot = entity.getBbHeight() * 0.5F;
        poseStack.translate(0.0F, pivot, 0.0F);
        // Negative X rotation tips the head forward, matching vanilla fall-flying (-90 - pitch).
        poseStack.mulPose(Axis.XP.rotationDegrees(-lean));
        poseStack.translate(0.0F, -pivot, 0.0F);
    }
}
