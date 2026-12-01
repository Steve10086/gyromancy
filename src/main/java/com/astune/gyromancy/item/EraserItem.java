package com.astune.gyromancy.item;

import com.astune.gyromancy.api.canvas.CanvasPenTool;
import com.astune.gyromancy.symbol.ManaPixelDetector;
import com.astune.painter.api.BlendMode;
import com.astune.painter.api.CanvasFace;
import com.astune.painter.api.IPaintProvider;
import com.astune.painter.api.PaintPattern;
import com.astune.painter.api.PaintProviders;
import com.astune.painter.api.PixelProvider;
import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.Level;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

import javax.annotation.Nullable;
import java.util.Collections;
import java.util.Map;
import java.util.Optional;

/**
 * Eraser tool that clears painted pixels and mana/glyph effect layers on
 * Pigmentum world canvases as well as portable entity canvases.
 */
public class EraserItem extends Item implements IPaintProvider, CanvasPenTool {
    public static final double DEFAULT_ERASER_DIAMETER = 2.0 / 16.0;
    private static final double STEP = 0.02;
    private static final Map<String, Integer> ERASED_EFFECTS = Map.of(
            ManaPixelDetector.MANA_EFFECT_KEY, 0,
            ManaPixelDetector.GLYPH_ID_KEY, 0,
            ManaPixelDetector.SYMBOL_ID_KEY, 0
    );

    private Vec3 lastHitLoc = null;

    public EraserItem() {
        super(new Properties()
                .stacksTo(1)
                .component(com.astune.painter.registry.ModDataComponents.CURRENT_COLOR.get(), 0x00000000)
                .component(com.astune.painter.registry.ModDataComponents.BRUSH_SIZE.get(), DEFAULT_ERASER_DIAMETER)
                .component(com.astune.painter.registry.ModDataComponents.FEATHER_STRENGTH.get(), 0.0f)
                .component(com.astune.painter.registry.ModDataComponents.OPACITY.get(), 1.0f)
                .component(com.astune.painter.registry.ModDataComponents.BLEND_MODE.get(), BlendMode.ERASE.name())
                .component(com.astune.painter.registry.ModDataComponents.STEP_SIZE.get(), STEP));
        PaintProviders.register(this, this);
    }

    @Override
    public Optional<Stroke> canvasStroke(ItemStack stack, Player player) {
        return Optional.of(new Stroke(0, 0));
    }

    @Nullable
    @Override
    public Integer getColor(ItemStack stack, Player player, Level level,
                            BlockPos pos, CanvasFace face, int pixelX, int pixelY) {
        return 0;
    }

    @Nullable
    @Override
    public PaintPattern getPattern(ItemStack stack, Player player, Level level,
                                   BlockPos pos, Vec3 hitLoc) {
        double diameter = stack.getOrDefault(
                com.astune.painter.registry.ModDataComponents.BRUSH_SIZE.get(),
                DEFAULT_ERASER_DIAMETER);
        if (diameter <= 0) return null;

        final double radius = diameter / 2.0;
        return new PaintPattern(diameter, diameter, new PixelProvider() {
            @Override
            public BlendMode getBlendMode() {
                return BlendMode.ERASE;
            }

            @Nullable
            @Override
            public Integer getPixel(double dx, double dy) {
                double cx = dx - radius;
                double cy = dy - radius;
                if (cx * cx + cy * cy > radius * radius) return null;
                return 0xFFFFFFFF;
            }

            @Override
            public Map<String, Integer> getEffectValues(double dx, double dy) {
                double cx = dx - radius;
                double cy = dy - radius;
                if (cx * cx + cy * cy > radius * radius) {
                    return Collections.emptyMap();
                }
                return ERASED_EFFECTS;
            }
        });
    }

    @Override
    public Double getStep() {
        return STEP;
    }

    @Override
    public boolean shouldPaint(Player player, @Nullable BlockHitResult result) {
        if (!(player.level().isClientSide
                && net.minecraft.client.Minecraft.getInstance().options.keyUse.isDown())) {
            return false;
        }
        if (result == null) return false;
        if (lastHitLoc == null) {
            lastHitLoc = result.getLocation();
            return true;
        }
        if (lastHitLoc.distanceTo(result.getLocation()) > getStep()) {
            lastHitLoc = result.getLocation();
            return true;
        }
        return false;
    }
}
