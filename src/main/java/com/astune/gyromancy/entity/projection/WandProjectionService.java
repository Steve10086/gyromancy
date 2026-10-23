package com.astune.gyromancy.entity.projection;

import com.astune.gyromancy.Gyromancy;
import com.astune.gyromancy.api.element.ManaElements;
import com.astune.gyromancy.api.geometry.SurfaceFrame;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.element.ManaIdTable;
import com.astune.gyromancy.item.WandItem;
import com.astune.gyromancy.registry.ModAttachments;
import com.astune.gyromancy.registry.ModDataComponents;
import com.astune.gyromancy.symbol.SymbolMana;
import com.astune.gyromancy.wand.WandLayout;
import com.astune.gyromancy.wand.WandSlotSnapshots;
import net.minecraft.world.InteractionHand;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.Level;
import net.neoforged.neoforge.event.tick.ServerTickEvent;

import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Set;
import java.util.List;
import java.util.Map;
import java.util.UUID;

/** Creates the world-side canvas entities that make a wand's arrays executable. */
public final class WandProjectionService {
    /** Minecraft runs at 20 ticks per second; 0.5 seconds is ten ticks. */
    static final long SECOND_PLANE_DELAY_TICKS = 10L;
    private static final Map<UUID, PendingProjection> PENDING_SECOND_PLANES =
            new LinkedHashMap<>();

    private WandProjectionService() {}

    public static void project(Level level, Player player, ItemStack wand,
                               WandLayout layout, InteractionHand hand) {
        if (!(level instanceof ServerLevel serverLevel)) return;
        discardOwned(serverLevel, player.getUUID());
        PENDING_SECOND_PLANES.remove(player.getUUID());

        WandSlotSnapshots snapshots = wand.getOrDefault(
                ModDataComponents.WAND_SLOT_SNAPSHOTS.get(), WandSlotSnapshots.EMPTY)
                .withSize(layout.slotCount());
        int arraysBefore = serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                .getAllArrayObjs().size();
        int populatedSlots = 0;
        int spawnedSlots = 0;
        int projectedGlyphs = 0;
        int manaId = wandManaId(wand);
        for (int slot = 0; slot < layout.slotCount(); slot++) {
            java.util.Optional<CanvasDocument> cachedDocument = snapshots.get(slot).document();
            if (cachedDocument.isEmpty()) continue;
            populatedSlots++;
            if (slot == 1 && snapshots.get(0).document().isPresent()) {
                PENDING_SECOND_PLANES.put(player.getUUID(), new PendingProjection(
                        serverLevel, player.getUUID(), snapshots, layout, hand, manaId,
                        serverLevel.getGameTime() + SECOND_PLANE_DELAY_TICKS));
                projectedGlyphs += cachedDocument.get().glyphs().size();
                continue;
            }
            CanvasDocument document = cachedDocument.get();
            projectedGlyphs += document.glyphs().size();
            if (spawnProjection(serverLevel, player, layout, hand, slot,
                    document, manaId)) {
                spawnedSlots++;
            }
        }
        int arraysAfter = serverLevel.getData(ModAttachments.ARRAY_MANAGER)
                .getAllArrayObjs().size();
        Gyromancy.LOGGER.info(
                "[Wand] Projection complete for {}: slots={}/{}, glyphs={}, activeArrays={}->{}",
                player.getScoreboardName(), spawnedSlots, populatedSlots,
                projectedGlyphs, arraysBefore, arraysAfter);
    }

    /** Runs the delayed second-plane creation on the server thread. */
    public static void onServerTick(ServerTickEvent.Post event) {
        Iterator<Map.Entry<UUID, PendingProjection>> iterator =
                PENDING_SECOND_PLANES.entrySet().iterator();
        while (iterator.hasNext()) {
            Map.Entry<UUID, PendingProjection> entry = iterator.next();
            PendingProjection pending = entry.getValue();
            if (pending.level().getServer() != event.getServer()) {
                iterator.remove();
                continue;
            }
            if (pending.level().getGameTime() < pending.dueGameTime()) continue;

            iterator.remove();
            Player player = pending.level().getPlayerByUUID(pending.owner());
            if (player == null || !player.isUsingItem()
                    || !(player.getUseItem().getItem()
                    instanceof com.astune.gyromancy.item.WandItem)) {
                continue;
            }
            java.util.Optional<CanvasDocument> document = pending.snapshots()
                    .get(1).document();
            if (document.isEmpty()) continue;

            if (spawnProjection(pending.level(), player, pending.layout(), pending.hand(),
                    1, document.get(), pending.manaId())) {
                Gyromancy.LOGGER.debug("[Wand] Delayed second projection spawned for {}",
                        player.getScoreboardName());
            }
        }
    }

    public static void stop(Level level, Player player) {
        if (!(level instanceof ServerLevel serverLevel)) return;
        PENDING_SECOND_PLANES.remove(player.getUUID());
        int removed = discardOwned(serverLevel, player.getUUID());
        Gyromancy.LOGGER.info("[Wand] Projection stopped for {}: removed={}",
                player.getScoreboardName(), removed);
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

    private static boolean spawnProjection(ServerLevel level, Player player,
                                            WandLayout layout, InteractionHand hand,
                                            int slot, CanvasDocument document, int manaId) {
        WandProjectionEntity projection = WandProjectionEntity.createFor(
                level, player, hand, layout.slotOffset(slot),
                copyForProjection(document, manaId));
        if (!level.addFreshEntity(projection)) {
            Gyromancy.LOGGER.warn("[Wand] Failed to add projection entity for player {}",
                    player.getScoreboardName());
            return false;
        }
        if (player instanceof ServerPlayer serverPlayer) {
            // The entity may not have entered the tracker yet when
            // CanvasCompileService.onPlaced broadcasts its snapshot.
            projection.sendSnapshot(serverPlayer, false);
        }
        return true;
    }

    private record PendingProjection(ServerLevel level, UUID owner,
                                     WandSlotSnapshots snapshots, WandLayout layout,
                                     InteractionHand hand, int manaId, long dueGameTime) {}

    /** Prevents cached glyph UUIDs from colliding when one canvas is projected repeatedly. */
    static CanvasDocument copyForProjection(CanvasDocument source, int manaId) {
        int[] effects = source.strokeEffects();
        List<CanvasGlyph> glyphs = new ArrayList<>();
        for (CanvasGlyph glyph : source.glyphs()) {
            int[] cells = glyph.cells();
            for (int cell : cells) {
                if (cell >= 0 && cell < effects.length) effects[cell] = manaId;
            }
            glyphs.add(new CanvasGlyph(UUID.randomUUID(), glyph.symbolId(), glyph.confidence(),
                    glyph.role(), glyph.frontX(), glyph.frontY(), glyph.length(), glyph.width(),
                    glyph.minX(), glyph.maxX(), glyph.minY(), glyph.maxY(), cells,
                    SymbolMana.solveCanvasGlyph(effects, cells, source.manaPixelArea())));
        }
        // A projection is compiled from its copied glyphs when it appears in
        // the world. Array records are only a legacy/material cache and must
        // not become a second activation path.
        return source.withRaster(source.colors(), effects).withCompileCache(glyphs, List.of());
    }

    private static int wandManaId(ItemStack wand) {
        return wand.getItem() instanceof WandItem wandItem
                ? wandItem.getManaId(wand)
                : ManaIdTable.FALLBACK_ID;
    }

    /**
     * Copies only selected recognized glyphs into a new projection document.
     * The raster is filtered as well, so unselected source strokes cannot leak
     * into the projected plane. Every projected symbol carries the supplied
     * mana id.
     */
    public static CanvasDocument copySelectedGlyphsForProjection(
            CanvasDocument source, Set<UUID> selectedGlyphIds, int manaId) {
        int[] colors = source.colors();
        int[] effects = source.strokeEffects();
        boolean[] selectedCells = new boolean[effects.length];
        for (CanvasGlyph glyph : source.glyphs()) {
            if (!selectedGlyphIds.contains(glyph.glyphUuid())) continue;
            for (int cell : glyph.cells()) {
                if (cell >= 0 && cell < selectedCells.length) selectedCells[cell] = true;
            }
        }
        for (int i = 0; i < selectedCells.length; i++) {
            if (!selectedCells[i]) {
                colors[i] = 0;
                effects[i] = 0;
            }
        }

        List<CanvasGlyph> glyphs = new ArrayList<>();
        for (CanvasGlyph glyph : source.glyphs()) {
            if (!selectedGlyphIds.contains(glyph.glyphUuid())) continue;
            int[] cells = glyph.cells();
            for (int cell : cells) {
                if (cell >= 0 && cell < effects.length) effects[cell] = manaId;
            }
            glyphs.add(new CanvasGlyph(UUID.randomUUID(), glyph.symbolId(), glyph.confidence(),
                    glyph.role(), glyph.frontX(), glyph.frontY(), glyph.length(), glyph.width(),
                    glyph.minX(), glyph.maxX(), glyph.minY(), glyph.maxY(), cells,
                    projectedMana(glyph, cells, effects, source.manaPixelArea())));
        }
        return new CanvasDocument(source.physicalWidth(), source.physicalHeight(),
                source.resolutionScale(), colors, effects, List.copyOf(glyphs), List.of());
    }

    /**
     * Copies selected glyphs while mapping the source outer-circle rectangle to
     * the complete output canvas. The output canvas keeps the source canvas'
     * physical size; only its local glyph geometry and raster are expanded.
     */
    public static CanvasDocument copySelectedGlyphsForProjection(
            CanvasDocument source,
            Set<UUID> selectedGlyphIds,
            PositionedGlyph sourceCircle,
            SurfaceFrame sourceFrame,
            int manaId) {
        double[] sourceBounds = normalizedSourceBounds(source, sourceCircle, sourceFrame);
        return copyWithNormalizedBounds(source, selectedGlyphIds,
                sourceBounds[0], sourceBounds[1], sourceBounds[2], sourceBounds[3], manaId);
    }

    /**
     * Copies selected glyphs while mapping one authored document circle to the
     * complete output canvas. The document is authoritative; no live world
     * geometry participates in the projection layout.
     */
    public static CanvasDocument copySelectedGlyphsForProjection(
            CanvasDocument source,
            Set<UUID> selectedGlyphIds,
            UUID sourceCircleId,
            int manaId) {
        for (CanvasGlyph glyph : source.glyphs()) {
            if (glyph.glyphUuid().equals(sourceCircleId)) {
                return copyWithNormalizedBounds(source, selectedGlyphIds,
                        glyph.minX(), glyph.maxX(), glyph.minY(), glyph.maxY(), manaId);
            }
        }
        return copySelectedGlyphsForProjection(source, selectedGlyphIds, manaId);
    }

    private static CanvasDocument copyWithNormalizedBounds(
            CanvasDocument source,
            Set<UUID> selectedGlyphIds,
            double sourceMinX,
            double sourceMaxX,
            double sourceMinY,
            double sourceMaxY,
            int manaId) {
        int width = source.resolutionWidth();
        int height = source.resolutionHeight();
        double left = clamp(sourceMinX);
        double right = clamp(sourceMaxX);
        double top = clamp(sourceMinY);
        double bottom = clamp(sourceMaxY);
        double sourceWidth = right - left;
        double sourceHeight = bottom - top;
        if (sourceWidth <= 1.0E-6 || sourceHeight <= 1.0E-6) {
            return copySelectedGlyphsForProjection(source, selectedGlyphIds, manaId);
        }

        double scaleX = 1.0 / sourceWidth;
        double scaleY = 1.0 / sourceHeight;
        int[] sourceColors = source.colors();
        int[] sourceEffects = source.strokeEffects();
        int[] colors = new int[sourceColors.length];
        int[] effects = new int[sourceEffects.length];

        List<CanvasGlyph> selectedSources = source.glyphs().stream()
                .filter(glyph -> selectedGlyphIds.contains(glyph.glyphUuid()))
                .toList();
        List<CanvasGlyph> mapped = selectedSources.stream()
                .map(glyph -> new CanvasGlyph(
                        UUID.randomUUID(),
                        glyph.symbolId(),
                        glyph.confidence(),
                        glyph.role(),
                        glyph.frontX() * scaleX,
                        glyph.frontY() * scaleY,
                        glyph.length() * Math.max(scaleX, scaleY),
                        glyph.width() * Math.max(scaleX, scaleY),
                        mapX(glyph.minX(), left, scaleX),
                        mapX(glyph.maxX(), left, scaleX),
                        mapY(glyph.minY(), top, scaleY),
                        mapY(glyph.maxY(), top, scaleY),
                        mapCells(glyph, width, height, left, top, scaleX, scaleY,
                                sourceColors, sourceEffects, colors, effects)))
                .toList();

        List<CanvasGlyph> glyphs = new ArrayList<>(mapped.size());
        for (int index = 0; index < mapped.size(); index++) {
            CanvasGlyph glyph = mapped.get(index);
            CanvasGlyph sourceGlyph = selectedSources.get(index);
            int[] cells = glyph.cells();
            for (int cell : cells) {
                if (cell >= 0 && cell < effects.length) effects[cell] = manaId;
            }
            glyphs.add(glyph.withManaElements(projectedMana(
                    sourceGlyph, cells, effects, source.manaPixelArea())));
        }

        return new CanvasDocument(source.physicalWidth(), source.physicalHeight(),
                source.resolutionScale(), colors, effects, List.copyOf(glyphs), List.of());
    }

    /**
     * Returns the source circle rectangle in canvas-normalized coordinates.
     * The document glyph is preferred so the projected layout always matches
     * the authored model; live world bounds are only a legacy fallback.
     */
    private static double[] normalizedSourceBounds(CanvasDocument source,
                                                   PositionedGlyph sourceCircle,
                                                   SurfaceFrame sourceFrame) {
        if (sourceCircle == null) {
            return new double[]{0.0, 1.0, 0.0, 1.0};
        }
        for (CanvasGlyph glyph : source.glyphs()) {
            if (glyph.glyphUuid().equals(sourceCircle.glyphUuid())) {
                return new double[]{
                        glyph.minX(), glyph.maxX(), glyph.minY(), glyph.maxY()
                };
            }
        }
        SurfaceFrame.SurfaceBounds circle = sourceCircle.boundsOn(sourceFrame);
        return new double[]{
                0.5 + circle.minU() / source.physicalWidth(),
                0.5 + circle.maxU() / source.physicalWidth(),
                0.5 - circle.maxV() / source.physicalHeight(),
                0.5 - circle.minV() / source.physicalHeight()
        };
    }

    /**
     * Geometry-only sources, such as the array configurator's projection
     * document, have no raster cells. Their mana elements are carried by the
     * source glyph itself and must be inherited instead of being re-solved
     * from an empty raster.
     */
    private static ManaElements projectedMana(
            CanvasGlyph sourceGlyph, int[] cells, int[] effects, double pixelArea) {
        if (sourceGlyph.cells().length == 0) {
            return sourceGlyph.manaElements();
        }
        return SymbolMana.solveCanvasGlyph(effects, cells, pixelArea);
    }

    private static int[] mapCells(
            CanvasGlyph glyph,
            int width,
            int height,
            double left,
            double top,
            double scaleX,
            double scaleY,
            int[] sourceColors,
            int[] sourceEffects,
            int[] colors,
            int[] effects) {
        java.util.ArrayList<Integer> mapped = new java.util.ArrayList<>();
        for (int cell : glyph.cells()) {
            if (cell < 0 || cell >= width * height) continue;
            int sourceX = cell % width;
            int sourceY = cell / width;
            double x0 = (sourceX / (double) width - left) * scaleX;
            double x1 = ((sourceX + 1.0) / width - left) * scaleX;
            double y0 = (sourceY / (double) height - top) * scaleY;
            double y1 = ((sourceY + 1.0) / height - top) * scaleY;
            int minX = Math.max(0, (int) Math.floor(x0 * width));
            int maxX = Math.min(width - 1, (int) Math.ceil(x1 * width) - 1);
            int minY = Math.max(0, (int) Math.floor(y0 * height));
            int maxY = Math.min(height - 1, (int) Math.ceil(y1 * height) - 1);
            if (minX > maxX || minY > maxY) continue;

            for (int y = minY; y <= maxY; y++) {
                for (int x = minX; x <= maxX; x++) {
                    int destination = y * width + x;
                    if (!mapped.contains(destination)) mapped.add(destination);
                    colors[destination] = sourceColors[cell];
                    effects[destination] = Math.max(effects[destination], sourceEffects[cell]);
                }
            }
        }
        return mapped.stream().mapToInt(Integer::intValue).toArray();
    }

    private static double mapX(double value, double left, double scale) {
        return (value - left) * scale;
    }

    private static double mapY(double value, double top, double scale) {
        return (value - top) * scale;
    }

    private static double clamp(double value) {
        return Math.max(0.0, Math.min(1.0, value));
    }
}
