package com.astune.gyromancy.mixin;

import com.astune.gyromancy.client.WindBootsPose;
import net.minecraft.client.model.HumanoidModel;
import net.minecraft.world.entity.LivingEntity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Unique;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.ModifyVariable;

/**
 * Forces Wind Boots flyers into a clean upright standing pose before
 * {@code LivingEntityRenderer} applies the whole-body lean rotation, preventing
 * camera pitch stacking on the head and speed-based leg/arm swing.
 */
@Mixin(HumanoidModel.class)
public abstract class HumanoidModelMixin {
    @Unique
    private boolean gyromancy$windBootsFlying(LivingEntity entity) {
        return WindBootsPose.isFlying(entity);
    }

    @ModifyVariable(method = "setupAnim(Lnet/minecraft/world/entity/LivingEntity;FFFFF)V",
            at = @At("HEAD"), argsOnly = true, ordinal = 1, require = 0)
    private float gyromancy$zeroLimbSwingAmount(float limbSwingAmount, LivingEntity entity) {
        return gyromancy$windBootsFlying(entity) ? 0.0F : limbSwingAmount;
    }

    @ModifyVariable(method = "setupAnim(Lnet/minecraft/world/entity/LivingEntity;FFFFF)V",
            at = @At("HEAD"), argsOnly = true, ordinal = 4, require = 0)
    private float gyromancy$zeroHeadPitch(float headPitch, LivingEntity entity) {
        return gyromancy$windBootsFlying(entity) ? 0.0F : headPitch;
    }
}
