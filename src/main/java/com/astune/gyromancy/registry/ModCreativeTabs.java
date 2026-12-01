package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.ink.InkRegistry;
import com.astune.gyromancy.item.InkBottleItem;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.item.CreativeModeTab;
import net.minecraft.world.item.CreativeModeTabs;
import net.neoforged.neoforge.registries.DeferredHolder;
import net.neoforged.neoforge.registries.DeferredRegister;

/**
 * Creative tab registrations for Gyromancy.
 */
public final class ModCreativeTabs {

    private ModCreativeTabs() {}

    public static final DeferredRegister<CreativeModeTab> CREATIVE_TABS =
            DeferredRegister.create(Registries.CREATIVE_MODE_TAB, Gyromancy.MODID);

    /** Main Gyromancy tab for all magical items and blocks */
    public static final DeferredHolder<CreativeModeTab, CreativeModeTab> GYROMANCY_TAB =
            CREATIVE_TABS.register("gyromancy", () -> CreativeModeTab.builder()
                    .title(Component.translatable("itemGroup.gyromancy"))
                    .withTabsBefore(CreativeModeTabs.COMBAT)
                    .icon(() -> ModItems.DEBUG_BRUSH.get().getDefaultInstance())
                    .displayItems((parameters, output) -> {
                        output.accept(ModItems.DEBUG_BRUSH.get());
                        output.accept(ModItems.PEN.get());
                        output.accept(ModItems.ERASER.get());
                        output.accept(ModItems.COMPASS.get());
                        output.accept(ModItems.INK_BOTTLE.get());
                        output.accept(ModItems.CREATIVE_INK.get());
                        for (ResourceLocation inkId : InkRegistry.INK_IDS) {
                            if (InkRegistry.CREATIVE_INK.equals(inkId)) continue;
                            output.accept(InkBottleItem.createFilled(
                                    inkId, InkBottleItem.MAX_INK));
                        }
                        output.accept(ModItems.CANVAS.get());
                        output.accept(ModItems.COPPER_RING.get());
                        output.accept(ModItems.COPPER_NUGGET.get());
                        output.accept(ModItems.STAMP.get());
                        output.accept(ModItems.WAND.get());
                        output.accept(ModItems.MANA_WAND.get());
                        output.accept(ModItems.CREATIVE_WAND.get());
                        output.accept(ModItems.ARRAY_CONFIGURATOR.get());
                        output.accept(ModItems.ELEMENT_RESONANCE_GLASSES.get());
                        output.accept(ModItems.WIND_BOOTS.get());
                        output.accept(ModItems.EARTH_PICKAXE.get());
                        output.accept(ModItems.WATER_SWORD.get());
                        output.accept(ModItems.RUNE_CARVING_TABLE.get());
                        output.accept(ModItems.GUIDEBOOK.get());
                        output.accept(ModItems.FIRE_CRYSTAL.get());
                        output.accept(ModItems.WATER_CRYSTAL.get());
                        output.accept(ModItems.WIND_CRYSTAL.get());
                        output.accept(ModItems.EARTH_CRYSTAL.get());
                        output.accept(ModItems.EARTH_CRYSTAL_ORE.get());
                        output.accept(ModItems.EARTH_CRYSTAL_SEED.get());
                        output.accept(ModItems.IRON_POWDER.get());
                        output.accept(ModItems.IRON_CRYSTAL_POTION.get());
                        output.accept(ModItems.IRON_CRYSTAL.get());
                        output.accept(ModItems.GOLD_POWDER.get());
                        output.accept(ModItems.GOLD_CRYSTAL_POTION.get());
                        output.accept(ModItems.GOLD_CRYSTAL.get());
                        output.accept(ModItems.DIAMOND_CRYSTAL_SEED.get());
                        output.accept(ModItems.MANA_ENRICHED_SOLUTION.get());
                        output.accept(ModItems.MANA_CRYSTAL_BLOCK.get());
                        output.accept(ModItems.MANA_INFUSED_STONE_BRICKS.get());
                        output.accept(ModItems.REDSTONE_MANA_INFUSED_STONE_BRICKS.get());
                        output.accept(ModItems.MANA_CRYSTAL_SHARD.get());
                        output.accept(ModItems.MANA_CRYSTAL.get());
                        output.accept(ModItems.LIGHT_CRYSTAL.get());
                        output.accept(ModItems.DARK_CRYSTAL.get());
                        output.accept(ModItems.SILVER_LOG.get());
                        output.accept(ModItems.SILVER_PLANKS.get());
                        output.accept(ModItems.SILVER_LEAVES.get());
                        output.accept(ModItems.WITHERED_SILVER_LEAVES.get());
                        output.accept(ModItems.SILVER_SAPLING.get());
                        output.accept(ModItems.SILVER_BRANCH.get());
                        output.accept(ModItems.MORTAR.get());
                        output.accept(ModItems.SILVER_POWDER.get());
                        output.accept(ModItems.FEATHER_POWDER.get());
                        output.accept(ModItems.DEEPSLATE_POWDER.get());
                        output.accept(ModItems.FISH_POWDER.get());
                        output.accept(ModItems.CHARCOAL_POWDER.get());
                        output.accept(ModItems.SUNFLOWER_POWDER.get());
                        output.accept(ModItems.FIRE_CRYSTAL_POWDER.get());
                        output.accept(ModItems.WATER_CRYSTAL_POWDER.get());
                        output.accept(ModItems.WIND_CRYSTAL_POWDER.get());
                        output.accept(ModItems.EARTH_CRYSTAL_POWDER.get());
                        output.accept(ModItems.LIGHT_CRYSTAL_POWDER.get());
                        output.accept(ModItems.DARK_CRYSTAL_POWDER.get());
                    })
                    .build());
}
