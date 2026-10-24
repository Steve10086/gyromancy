package com.astune.gyromancy.gametest;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ElementConcentrations;
import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.element.ElementStorageManager;
import com.astune.gyromancy.entity.projectile.LightSwordEntity;
import com.astune.gyromancy.entity.projectile.LightSwordLogic;
import com.astune.gyromancy.item.LightCrystalItem;
import com.astune.gyromancy.registry.ModItems;
import net.minecraft.core.BlockPos;
import net.minecraft.gametest.framework.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.world.Container;
import net.minecraft.world.entity.EntityType;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.effect.MobEffects;
import net.minecraft.world.entity.animal.Pig;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.ChunkPos;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.storage.loot.BuiltInLootTables;
import net.minecraft.world.RandomizableContainer;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.event.level.ChunkTicketLevelUpdatedEvent;
import net.neoforged.neoforge.gametest.GameTestHolder;
import net.neoforged.neoforge.gametest.PrefixGameTestTemplate;

import java.util.ArrayList;
import java.util.List;

/** Real server-level collision, lifetime, ownership and no-drop regressions. */
@GameTestHolder(Gyromancy.MODID)
@PrefixGameTestTemplate(false)
public final class LightSwordGameTests {
    private LightSwordGameTests() {}

    @GameTest(template = "light_sword_empty")
    public static void fixedFlightAndHundredTickLifetime(GameTestHelper helper) {
        Vec3 start = helper.absoluteVec(new Vec3(3, 5, 3));
        LightSwordEntity sword = sword(helper, start, new Vec3(0, 1, 0));
        for (int tick = 1; tick <= 99; tick++) {
            sword.tick();
            helper.assertTrue(sword.isAlive(), "Sword expired before 100 ticks");
            helper.assertTrue(Math.abs(sword.getY() - start.y - tick) < 1E-6, "Flight speed or gravity changed");
        }
        sword.tick();
        helper.assertTrue(sword.isRemoved(), "Sword did not expire at 100 ticks");
        helper.assertTrue(items(helper, sword.position()).isEmpty(), "Air expiry dropped an item");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void intactBlockExpiryIsTheOnlyFragmentDrop(GameTestHelper helper) {
        BlockPos pos = helper.absolutePos(new BlockPos(5, 3, 5));
        helper.getLevel().setBlockAndUpdate(pos, Blocks.STONE.defaultBlockState());
        LightSwordEntity sword = sword(helper, pos.getCenter().add(-1.5, 0, 0), new Vec3(1, 0, 0));
        sword.tick();
        helper.assertTrue(sword.isAlive() && sword.getDeltaMovement().lengthSqr() == 0, "Sword did not lodge");
        Vec3 contact = sword.position();
        forceLight(helper, sword.blockPosition());
        for (int tick = 1; tick < 100; tick++) sword.tick();
        helper.assertTrue(sword.isRemoved(), "Lodged sword exceeded its lifetime");
        List<ItemEntity> drops = items(helper, contact);
        helper.assertTrue(drops.size() == 1 && drops.getFirst().getItem().is(ModItems.LIGHT_CRYSTAL.get()),
                "Guaranteed-light block expiry must produce exactly one light crystal");
        drops.forEach(ItemEntity::discard);
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void fragmentDropExpiresAfterFiftyTicks(GameTestHelper helper) {
        BlockPos pos = helper.absolutePos(new BlockPos(5, 3, 5));
        helper.getLevel().setBlockAndUpdate(pos, Blocks.STONE.defaultBlockState());
        LightSwordEntity sword = sword(helper, pos.getCenter().add(-1.5, 0, 0), new Vec3(1, 0, 0));
        sword.tick();
        Vec3 contact = sword.position();
        forceLight(helper, sword.blockPosition());
        for (int tick = 1; tick < 100; tick++) sword.tick();
        List<ItemEntity> drops = items(helper, contact);
        helper.assertTrue(drops.size() == 1, "Expected exactly one fragment drop");
        ItemEntity drop = drops.getFirst();
        for (int tick = 0; tick < LightCrystalItem.FRAGMENT_LIFETIME_TICKS - 1; tick++) {
            drop.tick();
            helper.assertTrue(drop.isAlive(), "Fragment drop expired before its lifetime");
        }
        drop.tick();
        helper.assertTrue(drop.isRemoved(), "Fragment drop did not expire at its lifetime");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void ordinaryLightCrystalDropIgnoresFragmentLifetime(GameTestHelper helper) {
        Vec3 at = helper.absoluteVec(new Vec3(3, 5, 3));
        ItemEntity drop = new ItemEntity(helper.getLevel(), at.x, at.y, at.z,
                new ItemStack(ModItems.LIGHT_CRYSTAL.get()));
        drop.setDefaultPickUpDelay();
        helper.getLevel().addFreshEntity(drop);
        for (int tick = 0; tick < LightCrystalItem.FRAGMENT_LIFETIME_TICKS; tick++) {
            drop.tick();
        }
        helper.assertTrue(drop.isAlive(), "Unmarked light crystal drop expired");
        drop.discard();
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void externalBlockBreakDiscardsImmediatelyWithoutFragments(GameTestHelper helper) {
        BlockPos pos = helper.absolutePos(new BlockPos(5, 3, 5));
        helper.getLevel().setBlockAndUpdate(pos, Blocks.STONE.defaultBlockState());
        LightSwordEntity sword = sword(helper, pos.getCenter().add(-1.5, 0, 0), new Vec3(1, 0, 0));
        sword.tick();
        forceLight(helper, sword.blockPosition());
        helper.getLevel().setBlockAndUpdate(pos, Blocks.AIR.defaultBlockState());
        helper.assertTrue(sword.isRemoved(), "Broken support did not immediately discard its sword");
        helper.assertTrue(items(helper, pos.getCenter()).isEmpty(), "Broken support granted a fragment");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void repeatedHitsBreakContainersWithoutAnyDrops(GameTestHelper helper) {
        BlockPos pos = helper.absolutePos(new BlockPos(5, 3, 5));
        helper.getLevel().setBlockAndUpdate(pos, Blocks.CHEST.defaultBlockState());
        Container chest = (Container) helper.getLevel().getBlockEntity(pos);
        chest.setItem(0, new ItemStack(Items.DIAMOND, 12));
        bombard(helper, pos);
        helper.assertTrue(items(helper, pos.getCenter()).isEmpty(), "Broken chest dropped its contents or a sword");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void unopenedLootContainerCannotRegenerateDrops(GameTestHelper helper) {
        BlockPos pos = helper.absolutePos(new BlockPos(5, 3, 5));
        helper.getLevel().setBlockAndUpdate(pos, Blocks.CHEST.defaultBlockState());
        RandomizableContainer chest = (RandomizableContainer) helper.getLevel().getBlockEntity(pos);
        chest.setLootTable(BuiltInLootTables.SIMPLE_DUNGEON);
        bombard(helper, pos);
        helper.assertTrue(items(helper, pos.getCenter()).isEmpty(), "Unopened loot chest regenerated drops");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void creatureHitDealsTwoOwnerlessDamageAndDiscards(GameTestHelper helper) {
        Pig pig = helper.spawn(EntityType.PIG, new Vec3(5.5, 3, 5.5));
        pig.setNoAi(true);
        pig.setNoGravity(true);
        float before = pig.getHealth();
        LightSwordEntity sword = sword(helper, pig.position().add(-1, 0.5, 0), new Vec3(1, 0, 0));
        forceLight(helper, sword.blockPosition());
        sword.tick();
        helper.assertTrue(sword.isRemoved(), "Sword stuck in a non-player creature");
        helper.assertTrue(Math.abs(pig.getHealth() - before + 2) < 1E-6, "Wrong creature damage");
        assertSpectralGlowing(helper, pig);
        helper.assertTrue(pig.getLastDamageSource() != null && pig.getLastDamageSource().getEntity() == null
                && pig.getLastDamageSource().getDirectEntity() == sword, "Sword inherited an owner");
        helper.assertTrue(items(helper, pig.position()).isEmpty(), "Creature hit dropped a fragment");
        pig.discard();
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void playerAttachmentMovesAndExpiresWithoutFragments(GameTestHelper helper) {
        Player player = helper.makeMockPlayer(GameType.SURVIVAL);
        player.setPos(helper.absoluteVec(new Vec3(5.5, 3, 5.5)));
        helper.getLevel().addFreshEntity(player);
        LightSwordEntity sword = sword(helper, player.position().add(-1, 1, 0), new Vec3(1, 0, 0));
        sword.tick();
        helper.assertTrue(sword.isAlive() && sword.getDeltaMovement().lengthSqr() == 0, "Sword did not lodge on player");
        assertSpectralGlowing(helper, player);
        Vec3 local = LightSwordLogic.toPlayerFrame(sword.position().subtract(player.position()), player.yBodyRot);
        player.setPos(player.position().add(2, 0, 1));
        player.yBodyRot += 90;
        sword.tick();
        Vec3 expected = player.position().add(LightSwordLogic.fromPlayerFrame(local, player.yBodyRot));
        helper.assertTrue(sword.position().distanceTo(expected) < 1E-5, "Sword lost its player surface attachment");
        forceLight(helper, sword.blockPosition());
        for (int tick = 2; tick < 100; tick++) sword.tick();
        helper.assertTrue(sword.isRemoved(), "Player attachment exceeded lifetime");
        helper.assertTrue(items(helper, sword.position()).isEmpty(), "Player expiry dropped a fragment");
        player.discard();
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void saveLoadPreservesRemainingLifetime(GameTestHelper helper) {
        LightSwordEntity original = sword(helper, helper.absoluteVec(new Vec3(3, 5, 3)), new Vec3(0, 1, 0));
        for (int tick = 0; tick < 65; tick++) original.tick();
        CompoundTag tag = original.saveWithoutId(new CompoundTag());
        original.discard();
        LightSwordEntity restored = new LightSwordEntity(helper.getLevel(), Vec3.ZERO, 1, Vec3.ZERO);
        restored.load(tag);
        helper.getLevel().addFreshEntity(restored);
        for (int tick = 0; tick < 34; tick++) restored.tick();
        helper.assertTrue(restored.isAlive(), "Restored sword expired too soon");
        restored.tick();
        helper.assertTrue(restored.isRemoved(), "Reload reset the sword's lifetime");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void unloadedChunkDiscardsOnAddAndIsNotSaved(GameTestHelper helper) {
        LightSwordEntity sword = new LightSwordEntity(helper.getLevel(),
                new Vec3(10_000_000.0, 100.0, 10_000_000.0), 1, new Vec3(0, 1, 0));
        helper.assertTrue(!sword.shouldBeSaved(), "Sword in an unloaded chunk would be saved");
        helper.getLevel().addFreshEntity(sword);
        helper.assertTrue(sword.isRemoved(), "Sword survived being added to an unloaded chunk");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void chunkTicketLossDiscardsOnlySwordsInThatChunk(GameTestHelper helper) {
        LightSwordEntity sword = sword(helper, helper.absoluteVec(new Vec3(3, 5, 3)),
                new Vec3(0, 1, 0));
        long chunk = new ChunkPos(sword.blockPosition()).toLong();
        LightSwordEntity.onChunkTicketLevelUpdated(new ChunkTicketLevelUpdatedEvent(
                helper.getLevel(), chunk + 1L, 31, 32, null));
        LightSwordEntity.onChunkTicketLevelUpdated(new ChunkTicketLevelUpdatedEvent(
                helper.getLevel(), chunk, 32, 31, null));
        helper.assertTrue(sword.isAlive(),
                "Non-crossing or unrelated chunk event discarded the sword");
        LightSwordEntity.onChunkTicketLevelUpdated(new ChunkTicketLevelUpdatedEvent(
                helper.getLevel(), chunk, 31, 32, null));
        helper.assertTrue(sword.isRemoved(), "Sword survived leaving the entity-ticking range");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void unbreakableBlocksRemainIntact(GameTestHelper helper) {
        BlockPos pos = helper.absolutePos(new BlockPos(5, 3, 5));
        helper.getLevel().setBlockAndUpdate(pos, Blocks.BEDROCK.defaultBlockState());
        List<LightSwordEntity> swords = new ArrayList<>();
        for (int hit = 0; hit < 35; hit++) {
            LightSwordEntity sword = sword(helper, pos.getCenter().add(-1.5, 0, 0), new Vec3(1, 0, 0));
            swords.add(sword);
            sword.tick();
        }
        helper.assertTrue(helper.getLevel().getBlockState(pos).is(Blocks.BEDROCK), "Sword broke an unbreakable block");
        swords.forEach(LightSwordEntity::discard);
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void rejectedDamageDoesNotApplyGlowing(GameTestHelper helper) {
        Pig pig = helper.spawn(EntityType.PIG, new Vec3(5.5, 3, 5.5));
        pig.setNoAi(true);
        pig.setNoGravity(true);
        pig.setInvulnerable(true);
        float before = pig.getHealth();
        LightSwordEntity sword = sword(helper, pig.position().add(-1, 0.5, 0), new Vec3(1, 0, 0));
        sword.tick();
        helper.assertTrue(sword.isRemoved(), "Sword stuck in an invulnerable creature");
        helper.assertTrue(pig.getHealth() == before, "Invulnerable creature took damage");
        helper.assertTrue(!pig.hasEffect(MobEffects.GLOWING), "Rejected damage still applied glowing");
        pig.discard();
        helper.succeed();
    }

    private static void assertSpectralGlowing(GameTestHelper helper, LivingEntity target) {
        MobEffectInstance glowing = target.getEffect(MobEffects.GLOWING);
        helper.assertTrue(glowing != null && glowing.getDuration() == 200 && glowing.getAmplifier() == 0,
                "Damaging sword hit must apply the spectral arrow's 200-tick glowing effect");
    }

    private static void bombard(GameTestHelper helper, BlockPos pos) {
        List<LightSwordEntity> swords = new ArrayList<>();
        for (int hit = 0; hit < 40 && !helper.getLevel().getBlockState(pos).isAir(); hit++) {
            LightSwordEntity sword = sword(helper, pos.getCenter().add(-1.5, 0, 0), new Vec3(1, 0, 0));
            swords.add(sword);
            sword.tick();
        }
        helper.assertTrue(helper.getLevel().getBlockState(pos).isAir(), "Repeated hits did not break the block");
        helper.assertTrue(swords.stream().allMatch(LightSwordEntity::isRemoved), "Broken block left swords attached");
    }

    private static LightSwordEntity sword(GameTestHelper helper, Vec3 position, Vec3 facing) {
        LightSwordEntity sword = new LightSwordEntity(helper.getLevel(), position, 1, facing);
        helper.getLevel().addFreshEntity(sword);
        return sword;
    }

    private static void forceLight(GameTestHelper helper, BlockPos pos) {
        long[] values = new long[ElementType.COUNT];
        values[ElementType.LIGHT.ordinal()] = 20_000;
        ElementStorageManager.INSTANCE.set(helper.getLevel(), pos, new ElementConcentrations(values, new long[values.length]));
    }

    private static List<ItemEntity> items(GameTestHelper helper, Vec3 position) {
        return helper.getLevel().getEntitiesOfClass(ItemEntity.class, new AABB(position, position).inflate(2));
    }
}

