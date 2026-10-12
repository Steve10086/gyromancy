package com.astune.gyromancy.mixin;

import com.astune.gyromancy.entity.ball.MagicBallEntity;
import net.minecraft.world.entity.Entity;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

/** Routes direct projectile removals through the projectile's discard state. */
@Mixin(Entity.class)
public abstract class ProjectileDiscardMixin {
    @Inject(method = "discard", at = @At("HEAD"), cancellable = true)
    private void gyromancy$onDiscard(CallbackInfo callback) {
        if ((Object) this instanceof MagicBallEntity projectile
                && projectile.onDiscardRequested()) {
            callback.cancel();
        }
    }
}
