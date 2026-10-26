package com.astune.gyromancy.array.spell;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.array.MagicArrayManager;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.array.runtime.ArrayEffectLifecycle;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.entity.projection.WandProjectionEntity;
import com.astune.gyromancy.item.ArrayConfiguratorItem;
import com.astune.gyromancy.registry.GyromancyRegistries;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.network.chat.Component;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.item.ItemStack;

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

        SpellArrayModel model;
        CanvasDocument projectionDocument;
        try {
            model = SpellArrayModel.create(
                    config, id -> GyromancyRegistries.SYMBOL.get(id));
            projectionDocument = toProjectionDocument(model);
        } catch (RuntimeException exception) {
            Gyromancy.LOGGER.error(
                    "[ArrayConfigurator] Could not build the configured array model", exception);
            player.displayClientMessage(
                    Component.translatable("message.gyromancy.array_configurator.failed"), true);
            return false;
        }

        // A new summon replaces anything an interrupted previous summon left
        // behind, matching the wand's ownership cleanup.
        discardOwned(level, player.getUUID());

        WandProjectionEntity projection = WandProjectionEntity.createFor(
                level, player, hand, PLACEMENT_DISTANCE, projectionDocument);
        projection.setProjectionSize((float) model.outerCircleSize());
        projection.setDebugArrayMaterial(true);

        // Claim the glyph ids in the authored pre-order before the projection
        // enters the level. CanvasCompileService.onPlaced keeps the ids of
        // already registered glyphs, so the single placement activation already
        // sees the configured sequence and no post-placement rebuild is needed.
        List<UUID> preRegistered = preRegisterConfiguredOrder(
                level, projection, model.preOrderGlyphs());
        if (!level.addFreshEntity(projection)) {
            MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
            preRegistered.forEach(manager::unregisterGlyph);
            Gyromancy.LOGGER.warn("[ArrayConfigurator] Failed to add projection entity for {}",
                    player.getScoreboardName());
            return false;
        }

        return true;
    }

    /**
     * Bridges model geometry into the existing projection entity contract.
     * The 16x16 raster is an empty placeholder; the spell is defined by glyph
     * geometry and is neither generated from nor sent as canvas pixels.
     *
     * <p>This method only supplies structure. Op matching and compilation stay
     * in {@code CanvasCompileService} / {@code ArrayCompilePipeline} when the
     * projection is placed; no compiler is invoked here.</p>
     */
    private static CanvasDocument toProjectionDocument(SpellArrayModel model) {
        int physicalSize = (int) Math.clamp(
                (long) Math.ceil(model.outerCircleSize() - 1.0E-6), 1,
                CanvasDocument.MAX_PHYSICAL_SIZE);
        List<CanvasGlyph> glyphs = model.glyphs().stream()
                .map(SpellArrayPlacementService::canvasGlyph)
                .toList();
        return CanvasDocument.blank(physicalSize, physicalSize)
                .withCompileCache(glyphs, List.of());
    }

    private static CanvasGlyph canvasGlyph(SpellArrayModel.Glyph glyph) {
        return new CanvasGlyph(
                glyph.uuid(),
                glyph.symbolId(),
                1.0F,
                glyph.role(),
                glyph.frontX(),
                glyph.frontY(),
                glyph.length(),
                glyph.width(),
                glyph.minX(),
                glyph.maxX(),
                glyph.minY(),
                glyph.maxY(),
                new int[0],
                glyph.manaElements());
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
     * Registers the configured glyphs with fresh ids in authored pre-order
     * before the projection entity enters the level. The placement pipeline
     * would otherwise register runes before circles and assign glyph ids in
     * that order, which does not match the authored sequence.
     *
     * <p>Returns the registered glyph UUIDs so a failed placement can undo the
     * claims.
     */
    private static List<UUID> preRegisterConfiguredOrder(
            ServerLevel level, WandProjectionEntity projection,
            List<UUID> preOrderGlyphs) {
        MagicArrayManager manager = level.getData(ModAttachments.ARRAY_MANAGER);
        Map<UUID, CanvasGlyph> glyphsById = new HashMap<>();
        for (CanvasGlyph glyph : projection.document().glyphs()) {
            glyphsById.put(glyph.glyphUuid(), glyph);
        }

        List<UUID> registered = new ArrayList<>(preOrderGlyphs.size());
        List<PositionedGlyph> positioned = new ArrayList<>(preOrderGlyphs.size());
        for (UUID uuid : preOrderGlyphs) {
            CanvasGlyph glyph = glyphsById.get(uuid);
            if (glyph == null) continue;
            PositionedGlyph world = projection.worldGlyph(glyph, manager.nextGlyphId());
            manager.refreshGlyph(world);
            positioned.add(world);
            registered.add(uuid);
        }

        // Mirrors the placement pipeline: a glyph registered inside an existing
        // circle tears down the arrays rooted at its ancestors before the new
        // projection is compiled.
        for (PositionedGlyph world : positioned) {
            PositionedGlyph parent = manager.parentCircle(world);
            while (parent != null) {
                ArrayEffectLifecycle.deactivateForRootGlyph(level, parent.glyphUuid());
                parent = manager.parentCircle(parent);
            }
        }
        return List.copyOf(registered);
    }
}
