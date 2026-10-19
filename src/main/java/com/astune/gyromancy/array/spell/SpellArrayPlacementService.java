package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.ArrayObject;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.array.MagicArrayDetector;
import com.astune.gyromancy.array.runtime.ArrayEffectLifecycle;
import com.astune.gyromancy.canvas.CanvasEntity;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.entity.projection.WandProjectionEntity;
import com.astune.gyromancy.entity.projection.WandProjectionPose;
import com.astune.gyromancy.item.ArrayConfiguratorItem;
import com.astune.gyromancy.registry.GyromancyRegistries;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.core.Direction;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/**
 * Summons the configured spell array as a following projection while the
 * configurator is held, and dismisses it when the item is released.
 *
 * <p>The summoned entity follows the caster's view exactly like a wand
 * projection. Summoning again first removes every leftover projection owned by
 * the player, so an interrupted previous summon cannot stack entities.
 */
public final class SpellArrayPlacementService {
    public static final double PLACEMENT_DISTANCE = 1.5;

    private SpellArrayPlacementService() {}

    public static boolean summon(ServerLevel level, ServerPlayer player, InteractionHand hand) {
        ItemStack stack = player.getItemInHand(hand);
        if (!(stack.getItem() instanceof ArrayConfiguratorItem)) return false;

        SpellArrayConfig config = stack.getOrDefault(
                ModDataComponents.SPELL_ARRAY_CONFIG.get(), SpellArrayConfig.EMPTY);
        if (config.isEmpty()) {
            player.displayClientMessage(
                    Component.translatable("message.gyromancy.array_configurator.empty"), true);
            return false;
        }

        SpellArrayRasterizer.Result result;
        try {
            result = SpellArrayRasterizer.rasterize(
                    config, id -> GyromancyRegistries.SYMBOL.get(id));
        } catch (RuntimeException exception) {
            Gyromancy.LOGGER.error(
                    "[ArrayConfigurator] Could not rasterize the configured array", exception);
            player.displayClientMessage(
                    Component.translatable("message.gyromancy.array_configurator.failed"), true);
            return false;
        }

        // A new summon replaces anything an interrupted previous summon left
        // behind, matching the wand's ownership cleanup.
        discardOwned(level, player.getUUID());

        boolean mirror = WandProjectionPose.mirrorForHand(player.getMainArm(), hand);
        Vec3 view = player.getViewVector(1.0F).normalize();
        Vec3 center = WandProjectionPose.targetCenter(
                player.getEyePosition(), view, PLACEMENT_DISTANCE, player.getYRot(), mirror);

        WandProjectionEntity projection = WandProjectionEntity.create(
                level, center, Direction.getNearest(view), result.document(), player.getUUID(),
                view,
                player.getYRot() + 180.0F, player.getXRot(),
                (float) PLACEMENT_DISTANCE, mirror);
        if (!level.addFreshEntity(projection)) {
            Gyromancy.LOGGER.warn("[ArrayConfigurator] Failed to add projection entity for {}",
                    player.getScoreboardName());
            return false;
        }

        applyConfiguredOrder(level, projection, result);
        projection.sendSnapshot(player, false);
        return true;
    }

    /** Removes every projection owned by the player when the item is released. */
    public static void dismiss(ServerLevel level, ServerPlayer player) {
        discardOwned(level, player.getUUID());
    }

    private static int discardOwned(ServerLevel level, UUID owner) {
        List<WandProjectionEntity> owned = new ArrayList<>();
        for (Entity entity : level.getAllEntities()) {
            if (entity instanceof WandProjectionEntity projection
                    && owner.equals(projection.owner())) {
                owned.add(projection);
            }
        }
        owned.forEach(Entity::discard);
        return owned.size();
    }

    /**
     * The placement pipeline registers runes before circles and assigns glyph
     * ids in that order. Re-registering the glyphs with fresh ids in configured
     * pre-order restores the authored sequence order, then the arrays are
     * rebuilt from scratch.
     */
    private static void applyConfiguredOrder(ServerLevel level,
                                             CanvasEntity canvas,
                                             SpellArrayRasterizer.Result result) {
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);

        Map<UUID, CanvasGlyph> glyphsById = new HashMap<>();
        for (CanvasGlyph glyph : canvas.document().glyphs()) {
            glyphsById.put(glyph.glyphUuid(), glyph);
        }
        List<CanvasGlyph> ordered = new ArrayList<>(result.preOrderGlyphs().size());
        for (UUID uuid : result.preOrderGlyphs()) {
            CanvasGlyph glyph = glyphsById.get(uuid);
            if (glyph != null) ordered.add(glyph);
        }

        List<Integer> glyphIds = new ArrayList<>(ordered.size());
        for (int index = 0; index < ordered.size(); index++) {
            glyphIds.add(manager.nextGlyphId());
        }
        for (int index = 0; index < ordered.size(); index++) {
            manager.refreshGlyph(canvas.worldGlyph(ordered.get(index), glyphIds.get(index)));
        }

        for (ArrayObject array : manager.getArrayObjsForCanvas(canvas.getUUID())) {
            ArrayEffectLifecycle.deactivate(level, array);
        }
        ArrayEffectLifecycle.compileCirclesSmallestFirst(
                level, manager.getGlyphsForCanvas(canvas.getUUID()));
        MagicArrayDetector.syncWorldState(level);
    }
}
