package com.astune.gyromancy.item;

import net.minecraft.ChatFormatting;
import net.minecraft.core.BlockPos;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.sounds.SoundEvents;
import net.minecraft.sounds.SoundSource;
import net.minecraft.tags.BlockTags;
import net.minecraft.tags.TagKey;
import net.minecraft.world.InteractionResult;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.PickaxeItem;
import net.minecraft.world.item.Tier;
import net.minecraft.world.item.TooltipFlag;
import net.minecraft.world.item.context.UseOnContext;
import net.minecraft.world.item.crafting.Ingredient;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.state.BlockState;

import java.util.ArrayList;
import java.util.List;

/**
 * Tier-1 Earth Crystal Pickaxe: faster iron-tier mining speed and a right-click
 * 3x3x3 instant excavation burst (with cooldown) that consumes 2x durability per
 * block broken and only breaks blocks at or below iron harvest tier.
 */
public final class EarthPickaxeItem extends PickaxeItem {
    public static final int BURST_COOLDOWN_TICKS = 40;
    public static final int BURST_DURABILITY_COST = 2;

    public static final Tier EARTH_TIER = new Tier() {
        @Override
        public int getUses() {
            return 500;
        }

        @Override
        public float getSpeed() {
            return 9.0F;
        }

        @Override
        public float getAttackDamageBonus() {
            return 2.0F;
        }

        @Override
        public TagKey<Block> getIncorrectBlocksForDrops() {
            return BlockTags.INCORRECT_FOR_IRON_TOOL;
        }

        @Override
        public int getEnchantmentValue() {
            return 14;
        }

        @Override
        public Ingredient getRepairIngredient() {
            return Ingredient.of(Items.IRON_INGOT);
        }
    };

    public EarthPickaxeItem() {
        super(EARTH_TIER, new Properties().attributes(
                PickaxeItem.createAttributes(EARTH_TIER, 1.0F, -2.8F)));
    }

    /** Returns the 3x3x3 block positions centered on {@code center}. */
    public static List<BlockPos> area3x3x3(BlockPos center) {
        List<BlockPos> positions = new ArrayList<>(27);
        for (int dx = -1; dx <= 1; dx++) {
            for (int dy = -1; dy <= 1; dy++) {
                for (int dz = -1; dz <= 1; dz++) {
                    positions.add(center.offset(dx, dy, dz));
                }
            }
        }
        return List.copyOf(positions);
    }

    /** Returns whether a block is eligible for the iron-or-below instant 3x3 burst. */
    public static boolean canBurstBreak(BlockState state, Level level, BlockPos pos) {
        if (state == null || state.isAir() || !state.getFluidState().isEmpty()) return false;
        if (state.getDestroySpeed(level, pos) < 0.0F) return false;
        return !state.is(BlockTags.INCORRECT_FOR_IRON_TOOL);
    }

    @Override
    public InteractionResult useOn(UseOnContext context) {
        Player player = context.getPlayer();
        Level level = context.getLevel();
        if (player == null || player.getCooldowns().isOnCooldown(this)) {
            return InteractionResult.PASS;
        }

        BlockPos center = context.getClickedPos();
        List<BlockPos> targets = area3x3x3(center);

        boolean anyBreakable = false;
        for (BlockPos target : targets) {
            if (canBurstBreak(level.getBlockState(target), level, target)) {
                anyBreakable = true;
                break;
            }
        }
        if (!anyBreakable) return InteractionResult.PASS;

        if (!level.isClientSide && player instanceof ServerPlayer serverPlayer) {
            ItemStack stack = context.getItemInHand();
            EquipmentSlot slot = context.getHand() == net.minecraft.world.InteractionHand.MAIN_HAND
                    ? EquipmentSlot.MAINHAND : EquipmentSlot.OFFHAND;
            int broken = 0;
            for (BlockPos target : targets) {
                if (stack.isEmpty()) break;
                BlockState state = level.getBlockState(target);
                if (!canBurstBreak(state, level, target)) continue;
                if (serverPlayer.gameMode.destroyBlock(target)) {
                    broken++;
                    if (!serverPlayer.getAbilities().instabuild) {
                        stack.hurtAndBreak(BURST_DURABILITY_COST, serverPlayer, slot);
                    }
                }
            }
            if (broken > 0) {
                serverPlayer.getCooldowns().addCooldown(this, BURST_COOLDOWN_TICKS);
                level.playSound(null, center, SoundEvents.STONE_BREAK, SoundSource.PLAYERS, 1.0F, 0.85F);
                if (level instanceof net.minecraft.server.level.ServerLevel serverLevel) {
                    net.minecraft.world.phys.Vec3 faceNormal = net.minecraft.world.phys.Vec3.atLowerCornerOf(
                            context.getClickedFace().getNormal());
                    net.minecraft.world.phys.Vec3 surfacePos = context.getClickLocation();
                    net.minecraft.world.phys.Vec3 pickaxeHead = serverPlayer.getEyePosition()
                            .add(serverPlayer.getLookAngle().scale(0.65))
                            .add(0.0, -0.22, 0.0);
                    com.astune.gyromancy.network.ToolVfxPacket.broadcast(
                            serverLevel, null,
                            com.astune.gyromancy.network.ToolVfxPacket.KIND_EARTH_SHOCKWAVE,
                            pickaxeHead, surfacePos, faceNormal, net.minecraft.world.phys.Vec3.ZERO);
                }
            }
        }
        return InteractionResult.sidedSuccess(level.isClientSide);
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        super.appendHoverText(stack, context, tooltip, flag);
        tooltip.add(Component.translatable("item.gyromancy.earth_pickaxe.help")
                .withStyle(ChatFormatting.GRAY));
    }
}
