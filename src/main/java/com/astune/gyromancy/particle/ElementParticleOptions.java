package com.astune.gyromancy.particle;

import com.astune.gyromancy.registry.ModParticles;
import com.mojang.serialization.Codec;
import com.mojang.serialization.MapCodec;
import com.mojang.serialization.codecs.RecordCodecBuilder;
import net.minecraft.core.particles.ParticleOptions;
import net.minecraft.core.particles.ParticleType;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.ByteBufCodecs;
import net.minecraft.network.codec.StreamCodec;

/** A small element-tinted point used by the element concentration effect. */
public record ElementParticleOptions(int color, float size) implements ParticleOptions {
    public static final MapCodec<ElementParticleOptions> CODEC = RecordCodecBuilder.mapCodec(instance ->
            instance.group(
                    Codec.INT.fieldOf("color").forGetter(ElementParticleOptions::color),
                    Codec.FLOAT.fieldOf("size").forGetter(ElementParticleOptions::size)
            ).apply(instance, ElementParticleOptions::new));

    public static final StreamCodec<RegistryFriendlyByteBuf, ElementParticleOptions> STREAM_CODEC =
            StreamCodec.composite(
                    ByteBufCodecs.INT, ElementParticleOptions::color,
                    ByteBufCodecs.FLOAT, ElementParticleOptions::size,
                    ElementParticleOptions::new);

    public ElementParticleOptions {
        size = Float.isFinite(size) && size > 0.0F ? size : 1.0F / 64.0F;
    }

    @Override
    public ParticleType<?> getType() {
        return ModParticles.ELEMENT_CONCENTRATION.get();
    }
}
