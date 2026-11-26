package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.effect.MobEffect;
import net.minecraft.world.effect.MobEffectCategory;
import net.minecraft.world.entity.ai.attributes.AttributeModifier;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.neoforged.neoforge.registries.DeferredRegister;

/** Mob effects registered by Gyromancy. */
public final class ModMobEffects {
    private ModMobEffects() {}

    public static final DeferredRegister<MobEffect> MOB_EFFECTS =
            DeferredRegister.create(Registries.MOB_EFFECT, Gyromancy.MODID);

    /** Iron Skin: increases armor (+4) and attack damage (+2). */
    public static final Holder<MobEffect> IRON_SKIN = MOB_EFFECTS.register("iron_skin",
            () -> new SimpleMobEffect(MobEffectCategory.BENEFICIAL, 0xA8A8B0)
                    .addAttributeModifier(
                            Attributes.ARMOR,
                            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "effect.iron_skin.armor"),
                            4.0,
                            AttributeModifier.Operation.ADD_VALUE)
                    .addAttributeModifier(
                            Attributes.ATTACK_DAMAGE,
                            ResourceLocation.fromNamespaceAndPath(Gyromancy.MODID, "effect.iron_skin.attack_damage"),
                            2.0,
                            AttributeModifier.Operation.ADD_VALUE));

    /** Shiny: golden crystal potion status marker. */
    public static final Holder<MobEffect> SHINY = MOB_EFFECTS.register("shiny",
            () -> new SimpleMobEffect(MobEffectCategory.BENEFICIAL, 0xFFD700));

    private static final class SimpleMobEffect extends MobEffect {
        SimpleMobEffect(MobEffectCategory category, int color) {
            super(category, color);
        }
    }
}
