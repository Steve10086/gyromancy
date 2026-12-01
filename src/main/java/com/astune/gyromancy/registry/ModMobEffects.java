package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Holder;
import net.minecraft.core.registries.Registries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.effect.MobEffect;
import net.minecraft.world.effect.MobEffectCategory;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.ai.attributes.AttributeModifier;
import net.minecraft.world.entity.ai.attributes.Attributes;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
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

    /** Manaification: kills the affected entity upon expiration and leaves a Mana Crystal Block. */
    public static final Holder<MobEffect> MANAIFICATION = MOB_EFFECTS.register("manaification",
            ManaificationEffect::new);

    private static final class SimpleMobEffect extends MobEffect {
        SimpleMobEffect(MobEffectCategory category, int color) {
            super(category, color);
        }
    }

    private static final class ManaificationEffect extends MobEffect {
        ManaificationEffect() {
            super(MobEffectCategory.HARMFUL, 0x55E6FF);
        }

        @Override
        public boolean shouldApplyEffectTickThisTick(int duration, int amplifier) {
            return duration <= 1;
        }

        @Override
        public boolean applyEffectTick(LivingEntity entity, int amplifier) {
            Level level = entity.level();
            if (level.isClientSide) return true;
            BlockPos pos = entity.blockPosition();
            entity.hurt(level.damageSources().magic(), Float.MAX_VALUE);
            if (!entity.isAlive()) {
                placeManaCrystalBlock(level, pos);
            }
            return true;
        }

        private static void placeManaCrystalBlock(Level level, BlockPos origin) {
            BlockPos target = origin;
            if (!level.getBlockState(target).canBeReplaced()) {
                BlockPos above = origin.above();
                if (level.getBlockState(above).canBeReplaced()) {
                    target = above;
                } else {
                    return;
                }
            }
            level.setBlock(target, ModBlocks.MANA_CRYSTAL_BLOCK.get().defaultBlockState(), Block.UPDATE_ALL);
        }
    }
}
