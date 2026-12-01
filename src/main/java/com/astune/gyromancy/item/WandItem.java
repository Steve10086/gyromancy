package com.astune.gyromancy.item;

import com.astune.gyromancy.ink.InkRegistry;
import com.astune.gyromancy.registry.ModDataComponents;
import com.astune.gyromancy.wand.WandContents;
import com.astune.gyromancy.wand.WandElementShard;
import com.astune.gyromancy.wand.WandLayout;
import com.astune.gyromancy.wand.WandMenu;
import com.astune.gyromancy.wand.WandShardContents;
import com.astune.gyromancy.entity.projection.WandProjectionService;
import com.astune.gyromancy.wand.WandSlotSnapshots;
import net.minecraft.network.chat.Component;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResultHolder;
import net.minecraft.world.MenuProvider;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.TooltipFlag;
import net.minecraft.world.item.UseAnim;
import net.minecraft.ChatFormatting;
import net.minecraft.world.level.Level;

import java.util.List;

/** A reusable projector for cached canvas drawings and magic arrays. */
public class WandItem extends Item implements ProjectionCastingItem {
    private final WandLayout layout;

    public WandItem() {
        this(WandLayout.DEFAULT);
    }

    protected WandItem(WandLayout layout) {
        super(new Properties().stacksTo(1)
                .component(ModDataComponents.WAND_CONTENTS.get(), WandContents.EMPTY)
                .component(ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY)
                .component(ModDataComponents.WAND_SLOT_SNAPSHOTS.get(), WandSlotSnapshots.EMPTY));
        this.layout = layout;
    }

    public WandLayout layout() {
        return layout;
    }

    /** Returns the mana-only id used by wands without an elemental crystal. */
    public int getManaId() {
        return InkRegistry.MANA_INK_ID;
    }

    /** Returns the mana id selected by this wand's stored elemental crystal. */
    public int getManaId(ItemStack stack) {
        WandShardContents contents = stack.getOrDefault(
                ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY);
        return WandElementShard.manaIdFor(contents.stack());
    }

    @Override
    public InteractionResultHolder<ItemStack> use(Level level, Player player, InteractionHand hand) {
        ItemStack stack = player.getItemInHand(hand);
        if (player.isShiftKeyDown()) {
            if (!level.isClientSide) {
                player.openMenu(new WandMenuProvider(hand, menuTitle()));
            }
            return InteractionResultHolder.sidedSuccess(stack, level.isClientSide);
        }
        player.startUsingItem(hand);
        if (!level.isClientSide) {
            WandProjectionService.project(level, player, stack, layout, hand);
        }
        return InteractionResultHolder.consume(stack);
    }

    @Override
    public int getUseDuration(ItemStack stack, LivingEntity entity) {
        return 72_000;
    }

    @Override
    public UseAnim getUseAnimation(ItemStack stack) {
        return UseAnim.NONE;
    }

    protected Component menuTitle() {
        return Component.translatable("screen.gyromancy.wand");
    }

    @Override
    public void releaseUsing(ItemStack stack, Level level,
                             LivingEntity livingEntity, int timeLeft) {
        if (!level.isClientSide && livingEntity instanceof Player player) {
            WandProjectionService.stop(level, player);
        }
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        super.appendHoverText(stack, context, tooltip, flag);
        tooltip.add(Component.translatable("item.gyromancy.wand.slots", layout.slotCount(),
                layout.totalCapacity()));
        tooltip.add(Component.translatable("item.gyromancy.wand.help"));
        if (hasShardSocket()) {
            ItemStack shard = stack.getOrDefault(
                    ModDataComponents.WAND_SHARD.get(), WandShardContents.EMPTY).stack();
            var element = WandElementShard.elementOf(shard);
            tooltip.add((element == null
                    ? Component.translatable("item.gyromancy.wand.shard_help")
                    : Component.translatable("item.gyromancy.wand.shard_bonus",
                            Component.translatable(element.getTranslationKey())))
                    .withStyle(ChatFormatting.GRAY));
        } else {
            tooltip.add(Component.translatable("item.gyromancy.creative_wand.mana")
                    .withStyle(ChatFormatting.GRAY));
        }
    }

    protected boolean hasShardSocket() {
        return true;
    }

    /** Number of elemental crystal sockets supported by this wand (0, 1, or 2). */
    public int shardSlotCount() {
        return hasShardSocket() ? 1 : 0;
    }

    private static final class WandMenuProvider implements MenuProvider {
        private final InteractionHand hand;
        private final Component title;

        private WandMenuProvider(InteractionHand hand, Component title) {
            this.hand = hand;
            this.title = title;
        }

        @Override
        public Component getDisplayName() {
            return title;
        }

        @Override
        public net.minecraft.world.inventory.AbstractContainerMenu createMenu(
                int id, net.minecraft.world.entity.player.Inventory inventory, Player player) {
            return new WandMenu(id, inventory, hand);
        }

        @Override
        public void writeClientSideData(net.minecraft.world.inventory.AbstractContainerMenu menu,
                                        net.minecraft.network.RegistryFriendlyByteBuf buffer) {
            buffer.writeEnum(hand);
        }
    }
}
