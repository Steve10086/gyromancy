package com.astune.gyromancy.client.effect;

import com.astune.gyromancy.Gyromancy;
import com.astune.photon_gyro.client.fx.BlockEffectExecutor;
import com.astune.photon_gyro.client.fx.FX;
import com.astune.photon_gyro.client.fx.FXRuntime;
import com.astune.photon_gyro.client.fx.FXHelper;
import com.astune.photon_gyro.client.gameobject.IFXObject;
import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.Vec3;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.api.distmarker.OnlyIn;
import org.joml.Vector3f;

/**
 * Plays the one-shot {@code gyromancy:light_split} effect at a fragment drop's
 * exact world position.
 */
@OnlyIn(Dist.CLIENT)
public final class LightSplitEffect extends BlockEffectExecutor {
    private static final ResourceLocation FX_ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "light_split");

    private LightSplitEffect(FX fx, Level level, BlockPos pos, Vec3 position) {
        super(fx, level, pos);
        setAllowMulti(true);
        setForcedDeath(true);
        setOffset(new Vector3f(
                (float) (position.x - pos.getX() - 0.5),
                (float) (position.y - pos.getY() - 0.5),
                (float) (position.z - pos.getZ() - 0.5)));
    }

    /** Plays the split effect; silently skips when the definition is missing. */
    public static void onFx(Vec3 position) {
        Level level = Minecraft.getInstance().level;
        if (level == null) return;
        FX fx = FXHelper.getFX(FX_ID);
        if (fx == null) return;
        new LightSplitEffect(fx, level, BlockPos.containing(position), position).start();
    }

    @Override
    public void updateFXObjectTick(IFXObject fxObject) {
        FXRuntime runtime = getRuntime();
        if (runtime != null && fxObject == runtime.getRoot() && runtimeEnded()) {
            retire(CACHE, pos);
        }
    }
}
