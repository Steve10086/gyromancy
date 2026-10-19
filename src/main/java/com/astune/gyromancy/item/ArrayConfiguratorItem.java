package com.astune.gyromancy.item;

import com.astune.gyromancy.array.spell.SpellArrayConfig;
import com.astune.gyromancy.array.spell.SpellArrayPlacementService;
import com.astune.gyromancy.network.SpellArrayEditorSnapshotPacket;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.InteractionResultHolder;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.TooltipFlag;
import net.minecraft.world.item.UseAnim;
import net.minecraft.world.level.Level;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.List;
import java.util.Locale;

/**
 * Configurable spell array item.
 *
 * <p>Shift + right-click opens the tree editor. Holding right-click summons the
 * configured array as a projection that follows the player's view like a wand
 * projection; releasing the item dismisses it again.
 */
public class ArrayConfiguratorItem extends Item implements ProjectionCastingItem {

    public ArrayConfiguratorItem() {
        super(new Properties()
                .stacksTo(1)
                .component(ModDataComponents.SPELL_ARRAY_CONFIG.get(), SpellArrayConfig.EMPTY)
                .component(ModDataComponents.SPELL_ARRAY_REVISION.get(), 0));
    }

    @Override
    public InteractionResultHolder<ItemStack> use(Level level, Player player, InteractionHand hand) {
        ItemStack stack = player.getItemInHand(hand);
        if (player.isShiftKeyDown()) {
            if (!level.isClientSide && player instanceof ServerPlayer serverPlayer) {
                SpellArrayConfig config = stack.getOrDefault(
                        ModDataComponents.SPELL_ARRAY_CONFIG.get(), SpellArrayConfig.EMPTY);
                int revision = stack.getOrDefault(
                        ModDataComponents.SPELL_ARRAY_REVISION.get(), 0);
                PacketDistributor.sendToPlayer(serverPlayer,
                        new SpellArrayEditorSnapshotPacket(hand, revision, config));
            }
            return InteractionResultHolder.success(stack);
        }

        SpellArrayConfig config = stack.getOrDefault(
                ModDataComponents.SPELL_ARRAY_CONFIG.get(), SpellArrayConfig.EMPTY);
        if (config.isEmpty()) {
            if (!level.isClientSide && player instanceof ServerPlayer serverPlayer) {
                serverPlayer.displayClientMessage(
                        Component.translatable("message.gyromancy.array_configurator.empty"), true);
            }
            return InteractionResultHolder.fail(stack);
        }

        player.startUsingItem(hand);
        if (level instanceof ServerLevel serverLevel
                && player instanceof ServerPlayer serverPlayer) {
            if (!SpellArrayPlacementService.summon(serverLevel, serverPlayer, hand)) {
                return InteractionResultHolder.fail(stack);
            }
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

    @Override
    public void releaseUsing(ItemStack stack, Level level,
                             LivingEntity livingEntity, int timeLeft) {
        if (!level.isClientSide && livingEntity instanceof Player player) {
            SpellArrayPlacementService.dismiss((ServerLevel) level, (ServerPlayer) player);
        }
    }

    @Override
    public void appendHoverText(ItemStack stack, TooltipContext context,
                                List<Component> tooltip, TooltipFlag flag) {
        tooltip.add(Component.translatable("item.gyromancy.array_configurator.help"));
        SpellArrayConfig config = stack.getOrDefault(
                ModDataComponents.SPELL_ARRAY_CONFIG.get(), SpellArrayConfig.EMPTY);
        if (config.isEmpty()) {
            tooltip.add(Component.translatable("item.gyromancy.array_configurator.empty"));
        } else {
            tooltip.add(Component.translatable("item.gyromancy.array_configurator.summary",
                    formatSize(config.rootSize()), config.nodeCount()));
        }
    }

    private static String formatSize(double value) {
        return String.format(Locale.ROOT, "%.2f", value);
    }
}
