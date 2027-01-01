package com.astune.gyromancy.registry;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.block.CrystalBlock;
import com.astune.gyromancy.block.ManaInfusedStoneBricksBlock;
import com.astune.gyromancy.block.RedstoneManaInfusedStoneBricksBlock;
import com.astune.gyromancy.block.RuneCarvingTableBlock;
import com.astune.gyromancy.block.SilverLeavesBlock;
import com.astune.gyromancy.block.SilverLogBlock;
import com.astune.gyromancy.block.WitheredSilverLeavesBlock;
import com.astune.gyromancy.worldgen.SilverTreeGrower;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.SaplingBlock;
import net.minecraft.world.level.block.SoundType;
import net.minecraft.world.level.block.state.BlockBehaviour;
import net.minecraft.world.level.block.state.properties.NoteBlockInstrument;
import net.minecraft.world.level.material.MapColor;
import net.minecraft.world.level.material.PushReaction;
import net.neoforged.neoforge.registries.DeferredBlock;
import net.neoforged.neoforge.registries.DeferredRegister;

/**
 * Block registrations for Gyromancy.
 * Canvas blocks, ink cauldrons, and other magical apparatus blocks.
 */
public final class ModBlocks {

    private ModBlocks() {}

    public static final DeferredRegister.Blocks BLOCKS = DeferredRegister.createBlocks(Gyromancy.MODID);

    /** Workbench-like table which owns no persistent inventory. */
    public static final DeferredBlock<RuneCarvingTableBlock> RUNE_CARVING_TABLE =
            BLOCKS.register("rune_carving_table", RuneCarvingTableBlock::new);

    /** Element crystals grown by the matching crystal generation payloads. */
    public static final DeferredBlock<CrystalBlock> FIRE_CRYSTAL =
            BLOCKS.register("fire_crystal", CrystalBlock::fire);

    public static final DeferredBlock<CrystalBlock> WATER_CRYSTAL =
            BLOCKS.register("water_crystal", CrystalBlock::water);

    public static final DeferredBlock<CrystalBlock> WIND_CRYSTAL =
            BLOCKS.register("wind_crystal", CrystalBlock::wind);

    public static final DeferredBlock<CrystalBlock> EARTH_CRYSTAL =
            BLOCKS.register("earth_crystal", CrystalBlock::earth);

    public static final DeferredBlock<CrystalBlock> LIGHT_CRYSTAL =
            BLOCKS.register("light_crystal", CrystalBlock::light);

    public static final DeferredBlock<CrystalBlock> DARK_CRYSTAL =
            BLOCKS.register("dark_crystal", CrystalBlock::dark);

    /** Naturally generated & aggregation-grown ore that drops earth crystal powder. */
    public static final DeferredBlock<Block> EARTH_CRYSTAL_ORE =
            BLOCKS.register("earth_crystal_ore", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.STONE)
                    .instrument(NoteBlockInstrument.BASEDRUM)
                    .requiresCorrectToolForDrops()
                    .strength(3.0F, 3.0F)
                    .sound(SoundType.STONE)));

    /** Catalyst block crafted from earth crystal powder and sand; drops powder when mined. */
    public static final DeferredBlock<Block> EARTH_CRYSTAL_SEED =
            BLOCKS.register("earth_crystal_seed", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.DIRT)
                    .instrument(NoteBlockInstrument.BASEDRUM)
                    .requiresCorrectToolForDrops()
                    .strength(2.0F, 3.0F)
                    .sound(SoundType.AMETHYST)));

    /** Iron crystal catalyst block; obtained from iron crystal potion + deepslate, drops deepslate. */
    public static final DeferredBlock<Block> IRON_CRYSTAL =
            BLOCKS.register("iron_crystal", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.METAL)
                    .instrument(NoteBlockInstrument.BASEDRUM)
                    .requiresCorrectToolForDrops()
                    .strength(3.0F, 6.0F)
                    .sound(SoundType.DEEPSLATE)));

    /** Gold crystal catalyst block; obtained from gold crystal potion + deepslate, drops deepslate. */
    public static final DeferredBlock<Block> GOLD_CRYSTAL =
            BLOCKS.register("gold_crystal", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.GOLD)
                    .instrument(NoteBlockInstrument.BASEDRUM)
                    .requiresCorrectToolForDrops()
                    .strength(3.0F, 6.0F)
                    .sound(SoundType.DEEPSLATE)));

    /** Diamond crystal seed catalyst block; brewed in water ball, drops diamond. */
    public static final DeferredBlock<Block> DIAMOND_CRYSTAL_SEED =
            BLOCKS.register("diamond_crystal_seed", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.DIAMOND)
                    .instrument(NoteBlockInstrument.BASEDRUM)
                    .requiresCorrectToolForDrops()
                    .strength(3.5F, 6.0F)
                    .sound(SoundType.AMETHYST)
                    .noOcclusion()));

    /** Mana crystal block left behind by Manaification; drops mana crystal shards when mined. */
    public static final DeferredBlock<Block> MANA_CRYSTAL_BLOCK =
            BLOCKS.register("mana_crystal_block", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.COLOR_CYAN)
                    .instrument(NoteBlockInstrument.CHIME)
                    .requiresCorrectToolForDrops()
                    .strength(3.0F, 6.0F)
                    .lightLevel(state -> 7)
                    .sound(SoundType.AMETHYST)));

    /** Stone bricks infused with mana-enriched solution; preserve painted strokes when mined and rotate on place. */
    public static final DeferredBlock<ManaInfusedStoneBricksBlock> MANA_INFUSED_STONE_BRICKS =
            BLOCKS.register("mana_infused_stone_bricks", ManaInfusedStoneBricksBlock::new);

    /** Redstone variant of mana-infused stone bricks; emits level-15 signal when a painted rune's array activates. */
    public static final DeferredBlock<RedstoneManaInfusedStoneBricksBlock> REDSTONE_MANA_INFUSED_STONE_BRICKS =
            BLOCKS.register("redstone_mana_infused_stone_bricks", RedstoneManaInfusedStoneBricksBlock::new);

    /** River silver tree log; carries tip and natural-growth states. */
    public static final DeferredBlock<SilverLogBlock> SILVER_LOG =
            BLOCKS.register("silver_log", SilverLogBlock::new);

    /** Silver tree planks; standard wood-family building block. */
    public static final DeferredBlock<Block> SILVER_PLANKS =
            BLOCKS.register("silver_planks", () -> new Block(BlockBehaviour.Properties.of()
                    .mapColor(MapColor.WOOD)
                    .instrument(NoteBlockInstrument.BASS)
                    .strength(2.0F, 3.0F)
                    .sound(SoundType.WOOD)
                    .ignitedByLava()));

    /** Living silver leaves that wither without a non-leaf silver log nearby. */
    public static final DeferredBlock<SilverLeavesBlock> SILVER_LEAVES =
            BLOCKS.register("silver_leaves", SilverLeavesBlock::new);

    /** Withered silver leaves; always drop a silver branch. */
    public static final DeferredBlock<WitheredSilverLeavesBlock> WITHERED_SILVER_LEAVES =
            BLOCKS.register("withered_silver_leaves", WitheredSilverLeavesBlock::new);

    /** Sapling that grows the silver tree through {@link SilverTreeGrower}. */
    public static final DeferredBlock<SaplingBlock> SILVER_SAPLING =
            BLOCKS.register("silver_sapling", () -> new SaplingBlock(
                    SilverTreeGrower.SILVER,
                    BlockBehaviour.Properties.of()
                            .mapColor(MapColor.PLANT)
                            .noCollission()
                            .randomTicks()
                            .instabreak()
                            .sound(SoundType.GRASS)
                            .pushReaction(PushReaction.DESTROY)));
}
