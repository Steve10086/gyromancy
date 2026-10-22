package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.mojang.serialization.Codec;
import net.minecraft.resources.ResourceLocation;

/**
 * Keeps a placed effect facing the source array's current surface.
 *
 * <p>The payload is intentionally structure-free: the {@code loop} rune only
 * requests real-time tracking of the placement action, so it does not need to
 * re-run the position tree or resample positions.</p>
 */
public final class PlacementDirectionPayload extends EntityPayload {
    public static final ResourceLocation ID =
            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "placement_direction");
    public static final Codec<PlacementDirectionPayload> CODEC =
            Codec.unit(PlacementDirectionPayload::new);

    public PlacementDirectionPayload() {
    }

    @Override
    public ResourceLocation typeId() {
        return ID;
    }

    @Override
    protected Codec<PlacementDirectionPayload> codec() {
        return CODEC;
    }

    @Override
    public void onEntityTick(EntityTickContext ctx) {
        if (ctx.isClientSide() || ctx.owner() == null) return;
        SurfaceFrame frame = ctx.arrayFrame();
        if (frame == null) return;
        ctx.owner().setEffectDirection(frame.normal());
    }
}
