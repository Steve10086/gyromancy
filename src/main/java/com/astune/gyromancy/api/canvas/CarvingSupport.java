package com.astune.gyromancy.api.canvas;

import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.canvas.CanvasArrayRecord;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;

import java.awt.image.BufferedImage;
import java.io.InputStream;
import java.util.List;
import java.util.Optional;
import javax.imageio.ImageIO;

/**
 * Resolves {@link Carvable} handlers for both custom carvable items and
 * supported vanilla equipment (leather boots, iron pickaxe, iron sword).
 */
public final class CarvingSupport {
    public static final int VANILLA_CANVAS_SIZE = 64;
    public static final int VANILLA_RESOLUTION_SCALE =
            VANILLA_CANVAS_SIZE / CanvasDocument.PIXELS_PER_BLOCK;

    public static final int HD_TOOL_CANVAS_SIZE = 128;
    public static final int HD_TOOL_RESOLUTION_SCALE =
            HD_TOOL_CANVAS_SIZE / CanvasDocument.PIXELS_PER_BLOCK;

    private static final StampCanvasMaterial VANILLA_EQUIPMENT_MATERIAL = new StampCanvasMaterial(
            ResourceLocation.fromNamespaceAndPath("gyromancy", "textures/carve/equipment.png"),
            0xB8C0CC,
            1);

    private static final StampCanvasMaterial IRON_PICKAXE_MATERIAL = new StampCanvasMaterial(
            ResourceLocation.fromNamespaceAndPath("gyromancy", "textures/carve/iron_pickaxe.png"),
            0xB8C0CC,
            1);

    private static final StampCanvasMaterial IRON_SWORD_MATERIAL = new StampCanvasMaterial(
            ResourceLocation.fromNamespaceAndPath("gyromancy", "textures/carve/iron_sword.png"),
            0xB8C0CC,
            1);

    private static final StampCanvasMaterial LEATHER_BOOTS_MATERIAL = new StampCanvasMaterial(
            ResourceLocation.fromNamespaceAndPath("gyromancy", "textures/carve/leather_boots.png"),
            0x9A653A,
            1);

    private static final boolean[] IRON_PICKAXE_MASK = loadAlphaMask(
            "/assets/gyromancy/textures/carve/iron_pickaxe.png", HD_TOOL_CANVAS_SIZE);
    private static final boolean[] IRON_SWORD_MASK = loadAlphaMask(
            "/assets/gyromancy/textures/carve/iron_sword.png", HD_TOOL_CANVAS_SIZE);
    private static final boolean[] LEATHER_BOOTS_MASK = loadAlphaMask(
            "/assets/gyromancy/textures/carve/leather_boots.png", VANILLA_CANVAS_SIZE);

    private static final Carvable VANILLA_EQUIPMENT_CARVABLE = new Carvable() {
        @Override
        public CanvasDocument carvingCanvas(ItemStack stack) {
            int expectedScale = resolutionScaleFor(stack);
            CanvasDocument existing = stack.get(ModDataComponents.CARVING_DOCUMENT.get());
            if (existing != null && existing.resolutionScale() == expectedScale) {
                return existing;
            }
            return blankCanvasFor(expectedScale);
        }

        @Override
        public CarvingProperties carvingProperties(ItemStack stack) {
            if (stack.is(Items.IRON_PICKAXE)) {
                return new CarvingProperties(IRON_PICKAXE_MATERIAL, HD_TOOL_RESOLUTION_SCALE, IRON_PICKAXE_MASK);
            }
            if (stack.is(Items.IRON_SWORD)) {
                return new CarvingProperties(IRON_SWORD_MATERIAL, HD_TOOL_RESOLUTION_SCALE, IRON_SWORD_MASK);
            }
            if (stack.is(Items.LEATHER_BOOTS)) {
                return new CarvingProperties(LEATHER_BOOTS_MATERIAL, VANILLA_RESOLUTION_SCALE, LEATHER_BOOTS_MASK);
            }
            return new CarvingProperties(VANILLA_EQUIPMENT_MATERIAL, VANILLA_RESOLUTION_SCALE, null);
        }

        @Override
        public void setCarvedRunes(ItemStack stack, List<CanvasGlyph> runes) {
            CanvasDocument current = carvingCanvas(stack);
            stack.set(ModDataComponents.CARVING_DOCUMENT.get(),
                    current.withCompileCache(runes, current.arrays()));
        }

        @Override
        public void setCompiledAst(ItemStack stack, List<GroupNode> asts) {
            CanvasDocument current = carvingCanvas(stack);
            List<CanvasArrayRecord> arrays = Carvable.arrayRecordsFromAsts(asts);
            stack.set(ModDataComponents.CARVING_DOCUMENT.get(),
                    current.withCompileCache(current.glyphs(), arrays));
        }

        @Override
        public void applyCarving(ItemStack stack,
                                 CanvasDocument carvingDocument,
                                 CanvasDocument compiledDocument,
                                 List<GroupNode> asts) {
            List<CanvasArrayRecord> arrays = compiledDocument.arrays().isEmpty()
                    ? Carvable.arrayRecordsFromAsts(asts)
                    : compiledDocument.arrays();
            stack.set(ModDataComponents.CARVING_DOCUMENT.get(),
                    carvingDocument.withCompileCache(compiledDocument.glyphs(), arrays));
        }
    };

    private CarvingSupport() {}

    public static boolean isCarvable(ItemStack stack) {
        return resolve(stack).isPresent();
    }

    public static Optional<Carvable> resolve(ItemStack stack) {
        if (stack == null || stack.isEmpty()) return Optional.empty();
        if (stack.getItem() instanceof Carvable carvable) {
            return Optional.of(carvable);
        }
        if (isSupportedVanillaEquipment(stack)) {
            return Optional.of(VANILLA_EQUIPMENT_CARVABLE);
        }
        return Optional.empty();
    }

    public static boolean isSupportedVanillaEquipment(ItemStack stack) {
        return stack.is(Items.LEATHER_BOOTS)
                || stack.is(Items.IRON_PICKAXE)
                || stack.is(Items.IRON_SWORD)
                || stack.is(Items.PAPER)
                || isIronArmor(stack);
    }

    public static boolean isIronArmor(ItemStack stack) {
        return stack != null && (stack.is(Items.IRON_HELMET)
                || stack.is(Items.IRON_CHESTPLATE)
                || stack.is(Items.IRON_LEGGINGS)
                || stack.is(Items.IRON_BOOTS));
    }

    public static int resolutionScaleFor(ItemStack stack) {
        if (stack != null && (stack.is(Items.IRON_PICKAXE) || stack.is(Items.IRON_SWORD))) {
            return HD_TOOL_RESOLUTION_SCALE;
        }
        return VANILLA_RESOLUTION_SCALE;
    }

    public static CanvasDocument blankCanvas() {
        return blankCanvasFor(VANILLA_RESOLUTION_SCALE);
    }

    public static CanvasDocument blankCanvasFor(int resolutionScale) {
        int size = CanvasDocument.PIXELS_PER_BLOCK * resolutionScale;
        int length = size * size;
        return new CanvasDocument(1, 1, resolutionScale,
                new int[length], new int[length], List.of(), List.of());
    }

    private static boolean[] loadAlphaMask(String resourcePath, int expectedSize) {
        try (InputStream in = CarvingSupport.class.getResourceAsStream(resourcePath)) {
            if (in == null) return null;
            BufferedImage img = ImageIO.read(in);
            if (img == null || img.getWidth() != expectedSize || img.getHeight() != expectedSize) {
                return null;
            }
            boolean[] mask = new boolean[expectedSize * expectedSize];
            for (int y = 0; y < expectedSize; y++) {
                for (int x = 0; x < expectedSize; x++) {
                    mask[y * expectedSize + x] = ((img.getRGB(x, y) >>> 24) & 0xFF) >= 128;
                }
            }
            return mask;
        } catch (Exception e) {
            return null;
        }
    }
}
