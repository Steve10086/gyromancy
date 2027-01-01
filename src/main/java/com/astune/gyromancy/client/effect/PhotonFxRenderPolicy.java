package com.astune.gyromancy.client.effect;

import com.astune.photon_gyro.client.fx.FXRuntime;
import com.astune.photon_gyro.client.gameobject.IFXObject;
import com.astune.photon_gyro.client.gameobject.emitter.aratrail.AraTrailEmitter;
import com.astune.photon_gyro.client.gameobject.emitter.beam.BeamEmitter;
import com.astune.photon_gyro.client.gameobject.emitter.data.RendererSetting;
import com.astune.photon_gyro.client.gameobject.emitter.particle.ParticleEmitter;
import com.astune.photon_gyro.client.gameobject.emitter.renderpipeline.FXCompositeMode;
import com.astune.photon_gyro.client.gameobject.emitter.trail.TrailEmitter;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.api.distmarker.OnlyIn;
import org.jetbrains.annotations.Nullable;

/**
 * Applies the spell-effect render defaults to a live Photon runtime.
 *
 * <p>Photon's global default is {@link FXCompositeMode#LATE}, which composites the whole FX layer
 * after the level render and tests it against the opaque depth snapshot taken at
 * {@code AFTER_BLOCK_ENTITIES}. That snapshot predates the late entity sheets, translucent blocks,
 * the hand, clouds and weather, so deferred spell FX can draw over geometry that should occlude
 * them. Spell effects instead draw in place during the particle pass, against the live depth
 * buffer, and use camera-distance sorting for their translucent quads.</p>
 *
 * <p>Passing {@code null} for either setting leaves the authored Photon setting untouched, so a
 * specific effect can opt out of this policy and choose its own compositing/sorting behaviour.</p>
 */
@OnlyIn(Dist.CLIENT)
public final class PhotonFxRenderPolicy {
    public static final FXCompositeMode DEFAULT_COMPOSITE_MODE = FXCompositeMode.VANILLA;
    public static final RendererSetting.SortMode DEFAULT_SORT_MODE = RendererSetting.SortMode.DISTANCE;

    private PhotonFxRenderPolicy() {}

    /** Applies the default in-place, distance-sorted policy. */
    public static void apply(FXRuntime runtime) {
        apply(runtime, DEFAULT_COMPOSITE_MODE, DEFAULT_SORT_MODE);
    }

    /**
     * Applies an explicit render policy to every emitter in {@code runtime}.
     *
     * @param compositeMode the composite mode to force, or {@code null} to keep the authored value
     * @param sortMode      the vertex sorting mode to force, or {@code null} to keep the authored value
     */
    public static void apply(FXRuntime runtime, @Nullable FXCompositeMode compositeMode,
                             @Nullable RendererSetting.SortMode sortMode) {
        if (runtime == null) return;
        for (IFXObject object : runtime.getObjects().values()) {
            applyToObject(object, compositeMode, sortMode);
        }
    }

    private static void applyToObject(IFXObject object, @Nullable FXCompositeMode compositeMode,
                                      @Nullable RendererSetting.SortMode sortMode) {
        if (object instanceof ParticleEmitter emitter) {
            apply(emitter.runtime().renderer, compositeMode, sortMode);
            // Trails spawned by a particle emitter use the nested TrailConfig's shared runtime,
            // not the particle emitter's own runtime, so they need the same policy separately.
            apply(emitter.config.trails.config.defaultRenderRuntime, compositeMode, sortMode);
            apply(emitter.config.trails.araConfig.defaultRenderRuntime, compositeMode, sortMode);
        } else if (object instanceof TrailEmitter emitter) {
            apply(emitter.runtime().renderer, compositeMode, sortMode);
        } else if (object instanceof AraTrailEmitter emitter) {
            apply(emitter.runtime().renderer, compositeMode, sortMode);
        } else if (object instanceof BeamEmitter emitter) {
            apply(emitter.runtime().renderer, compositeMode, sortMode);
        }
    }

    private static void apply(RendererSetting.Runtime renderer, @Nullable FXCompositeMode compositeMode,
                              @Nullable RendererSetting.SortMode sortMode) {
        // These slots are only written by this policy (Photon's timeline does not animate
        // them), so clearing restores the authored value without disturbing timeline state.
        if (compositeMode != null) {
            renderer.compositeMode.set(compositeMode);
        } else {
            renderer.compositeMode.clear();
        }
        if (sortMode != null) {
            renderer.vertexSortingMode.set(sortMode);
        } else {
            renderer.vertexSortingMode.clear();
        }
    }
}
