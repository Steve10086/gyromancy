package com.astune.gyromancy.gametest;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.entity.ball.FireballEntity;
import com.astune.gyromancy.entity.ball.HugeFireballEntity;
import net.minecraft.gametest.framework.GameTest;
import net.minecraft.gametest.framework.GameTestHelper;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.gametest.GameTestHolder;
import net.neoforged.neoforge.gametest.PrefixGameTestTemplate;

import java.util.List;

/** Fireballs spawned above their own transformation size grow fully and then collapse instead of stabilizing or fusing. */
@GameTestHolder(Gyromancy.MODID)
@PrefixGameTestTemplate(false)
public final class FireballGameTests {
    private FireballGameTests() {}

    @GameTest(template = "light_sword_empty")
    public static void oversizedSpawnGrowsThenCollapsesWithoutFragments(GameTestHelper helper) {
        Vec3 position = helper.absoluteVec(new Vec3(3, 3, 3));
        FireballEntity fireball = fireball(helper, position, 7.0F);
        fireball.tick();
        helper.assertTrue(fireball.isAlive(), "Oversized fireball collapsed before growing");

        float largestSize = 0.0F;
        for (int i = 0; i < 200 && !fireball.isRemoved(); i++) {
            fireball.tick();
            largestSize = Math.max(largestSize, fireball.getBallSize());
        }

        helper.assertTrue(largestSize >= 6.0F,
                "Oversized fireball collapsed before reaching its full size, largest was " + largestSize);
        helper.assertTrue(fireball.isRemoved(), "Oversized fireball never collapsed");
        List<ItemEntity> drops = helper.getLevel()
                .getEntitiesOfClass(ItemEntity.class, new AABB(position, position).inflate(2));
        helper.assertTrue(drops.isEmpty(), "Unstable fireball dropped items");
        List<HugeFireballEntity> fused = helper.getLevel()
                .getEntitiesOfClass(HugeFireballEntity.class, new AABB(position, position).inflate(32));
        helper.assertTrue(fused.isEmpty(), "Unstable fireball fused instead of collapsing");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void justAboveTransformationSizeGrowsThenCollapses(GameTestHelper helper) {
        FireballEntity fireball = fireball(helper, helper.absoluteVec(new Vec3(3, 3, 3)), 6.01F);
        fireball.tick();
        helper.assertTrue(fireball.isAlive(),
                "Spawn just above the transformation size collapsed before growing");
        for (int i = 0; i < 200 && !fireball.isRemoved(); i++) {
            fireball.tick();
        }
        helper.assertTrue(fireball.isRemoved(),
                "Spawn just above the transformation size never collapsed");
        helper.succeed();
    }

    @GameTest(template = "light_sword_empty")
    public static void transformationSizeSpawnFusesInsteadOfCollapsing(GameTestHelper helper) {
        Vec3 position = helper.absoluteVec(new Vec3(3, 3, 3));
        FireballEntity fireball = fireball(helper, position, 6.0F);
        for (int i = 0; i < 200 && !fireball.isRemoved(); i++) {
            fireball.tick();
        }
        helper.assertTrue(fireball.isRemoved(),
                "Fireball spawned at the transformation size never fused");
        List<HugeFireballEntity> fused = helper.getLevel()
                .getEntitiesOfClass(HugeFireballEntity.class, new AABB(position, position).inflate(32));
        helper.assertTrue(!fused.isEmpty(),
                "Fireball spawned at the transformation size did not fuse");
        for (HugeFireballEntity huge : fused) {
            huge.discard();
        }
        helper.succeed();
    }

    private static FireballEntity fireball(GameTestHelper helper, Vec3 position, float size) {
        FireballEntity fireball = new FireballEntity(
                helper.getLevel(), position, Vec3.ZERO, Vec3.ZERO, size);
        helper.getLevel().addFreshEntity(fireball);
        return fireball;
    }
}
