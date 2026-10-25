package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.particle.ElementParticleOptions;
import com.mojang.serialization.MapCodec;
import net.minecraft.core.particles.ParticleType;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.RegistryFriendlyByteBuf;
import net.minecraft.network.codec.StreamCodec;
import net.neoforged.neoforge.registries.DeferredRegister;

import java.util.function.Supplier;

public final class ModParticles {
    private ModParticles() {}

    public static final DeferredRegister<ParticleType<?>> PARTICLE_TYPES =
            DeferredRegister.create(Registries.PARTICLE_TYPE, Gyromancy.MODID);

    public static final Supplier<ParticleType<ElementParticleOptions>> ELEMENT_CONCENTRATION =
            PARTICLE_TYPES.register("element_concentration", () -> new ParticleType<>(false) {
                @Override
                public MapCodec<ElementParticleOptions> codec() {
                    return ElementParticleOptions.CODEC;
                }

                @Override
                public StreamCodec<? super RegistryFriendlyByteBuf, ElementParticleOptions> streamCodec() {
                    return ElementParticleOptions.STREAM_CODEC;
                }
            });
}
