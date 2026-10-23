package com.astune.gyromancy.item;

import com.astune.gyromancy.network.LightSplitFxPacket;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;

/**
 * Light crystal item. Crystal drops from other sources behave like ordinary
 * items; only drops explicitly marked as light sword fragments expire on a
 * short timer and play the split effect.
 */
public final class LightCrystalItem extends Item {
    public static final int FRAGMENT_LIFETIME_TICKS = 50;
    private static final String FRAGMENT_DROP_TAG = "gyromancy:light_fragment_drop";

    public LightCrystalItem(Properties properties) {
        super(properties);
    }

    /** Marks one dropped crystal so it expires and shatters after its lifetime. */
    public static void markFragmentDrop(ItemEntity entity) {
        entity.getPersistentData().putBoolean(FRAGMENT_DROP_TAG, true);
    }

    /** Whether a marked drop at this age should shatter during its current tick. */
    public static boolean isFragmentExpired(int age) {
        return age + 1 >= FRAGMENT_LIFETIME_TICKS;
    }

    @Override
    public boolean onEntityItemUpdate(ItemStack stack, ItemEntity entity) {
        if (entity.level().isClientSide
                || !entity.getPersistentData().getBoolean(FRAGMENT_DROP_TAG)) {
            return false;
        }
        if (!isFragmentExpired(entity.getAge())) {
            return false;
        }
        if (entity.level() instanceof ServerLevel serverLevel) {
            LightSplitFxPacket.broadcast(serverLevel, entity.position());
        }
        entity.discard();
        return true;
    }
}
