package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.item.ArrayConfiguratorItem;
import com.astune.gyromancy.item.CompassItem;
import com.astune.gyromancy.item.DebugBrushItem;
import com.astune.gyromancy.item.GuidebookItem;
import com.astune.gyromancy.item.InkBottleItem;
import com.astune.gyromancy.item.LightCrystalItem;
import com.astune.gyromancy.item.ManaEnrichedSolutionItem;
import com.astune.gyromancy.item.ManaWandItem;
import com.astune.gyromancy.item.PenItem;
import com.astune.gyromancy.item.CanvasItem;
import com.astune.gyromancy.item.CopperRingItem;
import com.astune.gyromancy.item.CreativeInkItem;
import com.astune.gyromancy.item.CreativeWandItem;
import com.astune.gyromancy.item.CrystalPotionItem;
import com.astune.gyromancy.item.EarthPickaxeItem;
import com.astune.gyromancy.item.ElementResonanceGlassesItem;
import com.astune.gyromancy.item.EraserItem;
import com.astune.gyromancy.item.ManaEnrichedSolutionItem;
import com.astune.gyromancy.item.ManaWandItem;
import com.astune.gyromancy.item.PenItem;
import com.astune.gyromancy.item.StampItem;
import com.astune.gyromancy.item.WandItem;
import com.astune.gyromancy.item.WaterSwordItem;
import com.astune.gyromancy.item.WindBootsItem;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.item.BlockItem;
import net.minecraft.world.item.Item;
import net.neoforged.neoforge.registries.DeferredItem;
import net.neoforged.neoforge.registries.DeferredRegister;

/**
 * Item registrations for Gyromancy.
 * Pens, ink bottles, symbol scrolls, and other magical items.
 */
public final class ModItems {

    private ModItems() {}

    public static final DeferredRegister.Items ITEMS = DeferredRegister.createItems(Gyromancy.MODID);

    /** Debug brush that paints single-pixel mana dots for symbol testing */
    public static final DeferredItem<DebugBrushItem> DEBUG_BRUSH = ITEMS.register("debug_brush",
            DebugBrushItem::new);

    /** Main-hand pen that reads offhand ink and paints on canvas blocks */
    public static final DeferredItem<PenItem> PEN = ITEMS.register("pen", PenItem::new);

    /** Eraser that clears painted strokes and mana/glyph layers from canvases */
    public static final DeferredItem<EraserItem> ERASER = ITEMS.register("eraser", EraserItem::new);

    /** Compass that paints a radius-controlled circle or arc. */
    public static final DeferredItem<CompassItem> COMPASS = ITEMS.register("compass", CompassItem::new);

    /** Offhand ink bottle providing color, mana, and effect layers */
    public static final DeferredItem<InkBottleItem> INK_BOTTLE = ITEMS.register("ink_bottle",
            InkBottleItem::new);

    /** Infinite-use ink item with the creative all-elements ink id. */
    public static final DeferredItem<CreativeInkItem> CREATIVE_INK = ITEMS.register(
            "creative_ink", CreativeInkItem::new);

    /** Portable entity-backed drawing surface. */
    public static final DeferredItem<CanvasItem> CANVAS = ITEMS.register("canvas",
            CanvasItem::new);

    /** Carvable 64x64 copper ring used as an intermediate crafting material. */
    public static final DeferredItem<CopperRingItem> COPPER_RING = ITEMS.register("copper_ring",
            CopperRingItem::new);

    /** Copper nugget used to craft copper rings. */
    public static final DeferredItem<Item> COPPER_NUGGET = ITEMS.register("copper_nugget",
            () -> new Item(new Item.Properties()));

    /** Reusable painting pattern captured from a Painter canvas face. */
    public static final DeferredItem<StampItem> STAMP = ITEMS.register("stamp",
            StampItem::new);

    /** Default two-plane wand: two canvas slots at one and one-and-a-half blocks. */
    public static final DeferredItem<WandItem> WAND = ITEMS.register("wand",
            WandItem::new);

    /** Tier-2 mana wand: doubled mana output and two elemental crystal sockets. */
    public static final DeferredItem<ManaWandItem> MANA_WAND = ITEMS.register("mana_wand",
            ManaWandItem::new);

    /** Creative wand with a built-in all-elements mana id and no crystal socket. */
    public static final DeferredItem<CreativeWandItem> CREATIVE_WAND = ITEMS.register(
            "creative_wand", CreativeWandItem::new);

    /** Configurable spell array item: shift-use edits the tree, use places it. */
    public static final DeferredItem<ArrayConfiguratorItem> ARRAY_CONFIGURATOR = ITEMS.register(
            "array_configurator", ArrayConfiguratorItem::new);

    /** Helmet equipment which enables in-world and canvas rune syntax hints. */
    public static final DeferredItem<ElementResonanceGlassesItem> ELEMENT_RESONANCE_GLASSES =
            ITEMS.register("element_resonance_glasses",
                    ElementResonanceGlassesItem::new);

    /** Tier-1 Wind Crystal Boots: mid-air camera-up thrust, drained by water/rain. */
    public static final DeferredItem<WindBootsItem> WIND_BOOTS =
            ITEMS.register("wind_boots", WindBootsItem::new);

    /** Tier-1 Earth Crystal Pickaxe: faster mining + right-click 3x3 instant burst. */
    public static final DeferredItem<EarthPickaxeItem> EARTH_PICKAXE =
            ITEMS.register("earth_pickaxe", EarthPickaxeItem::new);

    /** Tier-1 Water Crystal Sword: area knockback + bonus damage in water/rain. */
    public static final DeferredItem<WaterSwordItem> WATER_SWORD =
            ITEMS.register("water_sword", WaterSwordItem::new);

    /** Block item for the non-persistent rune carving table. */
    public static final DeferredItem<BlockItem> RUNE_CARVING_TABLE = ITEMS.register(
            "rune_carving_table",
            () -> new BlockItem(ModBlocks.RUNE_CARVING_TABLE.get(), new Item.Properties()));

    /** In-game manual for the basic Gyromancy workflow. */
    public static final DeferredItem<GuidebookItem> GUIDEBOOK = ITEMS.register(
            "guidebook", GuidebookItem::new);

    /** Unplaceable crystal drops harvested from grown element crystal blocks. */
    public static final DeferredItem<Item> FIRE_CRYSTAL = ITEMS.register(
            "fire_crystal", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> WATER_CRYSTAL = ITEMS.register(
            "water_crystal", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> WIND_CRYSTAL = ITEMS.register(
            "wind_crystal", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> EARTH_CRYSTAL = ITEMS.register(
            "earth_crystal", () -> new Item(new Item.Properties()));

    public static final DeferredItem<LightCrystalItem> LIGHT_CRYSTAL = ITEMS.register(
            "light_crystal", () -> new LightCrystalItem(new Item.Properties()));

    public static final DeferredItem<Item> DARK_CRYSTAL = ITEMS.register(
            "dark_crystal", () -> new Item(new Item.Properties()));

    public static final DeferredItem<BlockItem> EARTH_CRYSTAL_ORE = ITEMS.register(
            "earth_crystal_ore", () -> new BlockItem(ModBlocks.EARTH_CRYSTAL_ORE.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> EARTH_CRYSTAL_SEED = ITEMS.register(
            "earth_crystal_seed", () -> new BlockItem(ModBlocks.EARTH_CRYSTAL_SEED.get(), new Item.Properties()));

    public static final DeferredItem<Item> IRON_POWDER = ITEMS.register(
            "iron_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> GOLD_POWDER = ITEMS.register(
            "gold_powder", () -> new Item(new Item.Properties()));

    /** 1:20 (1600 ticks) Iron Skin buff; right-click deepslate -> iron_crystal. */
    public static final DeferredItem<CrystalPotionItem> IRON_CRYSTAL_POTION = ITEMS.register(
            "iron_crystal_potion", () -> new CrystalPotionItem(
                    ModBlocks.IRON_CRYSTAL,
                    entity -> entity.addEffect(new MobEffectInstance(ModMobEffects.IRON_SKIN, 1600, 0))));

    /** 1:20 (1600 ticks) Shiny + instant heal + 4 absorption HP + hunger; right-click deepslate -> gold_crystal. */
    public static final DeferredItem<CrystalPotionItem> GOLD_CRYSTAL_POTION = ITEMS.register(
            "gold_crystal_potion", () -> new CrystalPotionItem(
                    ModBlocks.GOLD_CRYSTAL,
                    entity -> {
                        entity.addEffect(new MobEffectInstance(ModMobEffects.SHINY, 1600, 0));
                        entity.addEffect(new MobEffectInstance(MobEffects.HEAL, 1, 0));
                        entity.addEffect(new MobEffectInstance(MobEffects.ABSORPTION, 1600, 0));
                        entity.addEffect(new MobEffectInstance(MobEffects.HUNGER, 1600, 0));
                    }));

    public static final DeferredItem<BlockItem> IRON_CRYSTAL = ITEMS.register(
            "iron_crystal", () -> new BlockItem(ModBlocks.IRON_CRYSTAL.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> GOLD_CRYSTAL = ITEMS.register(
            "gold_crystal", () -> new BlockItem(ModBlocks.GOLD_CRYSTAL.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> DIAMOND_CRYSTAL_SEED = ITEMS.register(
            "diamond_crystal_seed", () -> new BlockItem(ModBlocks.DIAMOND_CRYSTAL_SEED.get(), new Item.Properties()));

    /** Mana-enriched solution brewed in high-mana water ball; inflicts Manaification when drunk. */
    public static final DeferredItem<ManaEnrichedSolutionItem> MANA_ENRICHED_SOLUTION = ITEMS.register(
            "mana_enriched_solution", ManaEnrichedSolutionItem::new);

    /** Mana crystal block left behind by Manaification. */
    public static final DeferredItem<BlockItem> MANA_CRYSTAL_BLOCK = ITEMS.register(
            "mana_crystal_block", () -> new BlockItem(ModBlocks.MANA_CRYSTAL_BLOCK.get(), new Item.Properties()));

    /** Mana-infused stone bricks preserving painted patterns across mining and placement. */
    public static final DeferredItem<BlockItem> MANA_INFUSED_STONE_BRICKS = ITEMS.register(
            "mana_infused_stone_bricks",
            () -> new BlockItem(ModBlocks.MANA_INFUSED_STONE_BRICKS.get(), new Item.Properties()));

    /** Redstone mana-infused stone bricks emitting level-15 signal when a painted array activates. */
    public static final DeferredItem<BlockItem> REDSTONE_MANA_INFUSED_STONE_BRICKS = ITEMS.register(
            "redstone_mana_infused_stone_bricks",
            () -> new BlockItem(ModBlocks.REDSTONE_MANA_INFUSED_STONE_BRICKS.get(), new Item.Properties()));

    /** Shards dropped by mining a mana crystal block. */
    public static final DeferredItem<Item> MANA_CRYSTAL_SHARD = ITEMS.register(
            "mana_crystal_shard", () -> new Item(new Item.Properties()));

    /** Tier-1 automation capstone material smelted from mana-enriched solution in a high-mana fireball. */
    public static final DeferredItem<Item> MANA_CRYSTAL = ITEMS.register(
            "mana_crystal", () -> new Item(new Item.Properties()));

    /** Placeable silver tree log. */
    public static final DeferredItem<BlockItem> SILVER_LOG = ITEMS.register(
            "silver_log", () -> new BlockItem(ModBlocks.SILVER_LOG.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> SILVER_PLANKS = ITEMS.register(
            "silver_planks", () -> new BlockItem(ModBlocks.SILVER_PLANKS.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> SILVER_LEAVES = ITEMS.register(
            "silver_leaves", () -> new BlockItem(ModBlocks.SILVER_LEAVES.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> WITHERED_SILVER_LEAVES = ITEMS.register(
            "withered_silver_leaves",
            () -> new BlockItem(ModBlocks.WITHERED_SILVER_LEAVES.get(), new Item.Properties()));

    public static final DeferredItem<BlockItem> SILVER_SAPLING = ITEMS.register(
            "silver_sapling", () -> new BlockItem(ModBlocks.SILVER_SAPLING.get(), new Item.Properties()));

    /** Drop of withered silver leaves; grinding input for silver powder. */
    public static final DeferredItem<Item> SILVER_BRANCH = ITEMS.register(
            "silver_branch", () -> new Item(new Item.Properties()));

    /** Fixed durability of the crafting mortar. */
    public static final int MORTAR_DURABILITY = 256;

    /** Crafting mortar used to grind silver materials; damaged instead of consumed. */
    public static final DeferredItem<Item> MORTAR = ITEMS.register(
            "mortar", () -> new Item(new Item.Properties().durability(MORTAR_DURABILITY)));

    /** Ground silver tree product; no further use yet. */
    public static final DeferredItem<Item> SILVER_POWDER = ITEMS.register(
            "silver_powder", () -> new Item(new Item.Properties()));

    /** Mortar-ground powders; no further use yet. */
    public static final DeferredItem<Item> FEATHER_POWDER = ITEMS.register(
            "feather_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> DEEPSLATE_POWDER = ITEMS.register(
            "deepslate_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> FISH_POWDER = ITEMS.register(
            "fish_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> CHARCOAL_POWDER = ITEMS.register(
            "charcoal_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> SUNFLOWER_POWDER = ITEMS.register(
            "sunflower_powder", () -> new Item(new Item.Properties()));

    /** Mortar-ground element crystal powders; ink mixing inputs. */
    public static final DeferredItem<Item> FIRE_CRYSTAL_POWDER = ITEMS.register(
            "fire_crystal_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> WATER_CRYSTAL_POWDER = ITEMS.register(
            "water_crystal_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> WIND_CRYSTAL_POWDER = ITEMS.register(
            "wind_crystal_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> EARTH_CRYSTAL_POWDER = ITEMS.register(
            "earth_crystal_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> LIGHT_CRYSTAL_POWDER = ITEMS.register(
            "light_crystal_powder", () -> new Item(new Item.Properties()));

    public static final DeferredItem<Item> DARK_CRYSTAL_POWDER = ITEMS.register(
            "dark_crystal_powder", () -> new Item(new Item.Properties()));
}
