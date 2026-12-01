package com.astune.gyromancy.api.canvas;

import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.canvas.CanvasArrayRecord;
import com.astune.gyromancy.canvas.CanvasDocument;
import com.astune.gyromancy.canvas.CanvasGlyph;
import com.astune.gyromancy.registry.ModDataComponents;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;

import java.util.List;
import java.util.Optional;

/**
 * Resolves {@link Carvable} handlers for both custom carvable items and
 * supported vanilla equipment (leather boots, iron pickaxe, iron sword).
 */
public final class CarvingSupport {
    public static final int VANILLA_CANVAS_SIZE = 64;
    public static final int VANILLA_RESOLUTION_SCALE =
            VANILLA_CANVAS_SIZE / CanvasDocument.PIXELS_PER_BLOCK;

    private static final StampCanvasMaterial VANILLA_EQUIPMENT_MATERIAL = new StampCanvasMaterial(
            ResourceLocation.fromNamespaceAndPath("gyromancy", "textures/carve/equipment.png"),
            0xB8C0CC,
            1);

    private static final Carvable VANILLA_EQUIPMENT_CARVABLE = new Carvable() {
        @Override
        public CanvasDocument carvingCanvas(ItemStack stack) {
            return stack.getOrDefault(ModDataComponents.CARVING_DOCUMENT.get(), blankCanvas());
        }

        @Override
        public CarvingProperties carvingProperties(ItemStack stack) {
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

    public static CanvasDocument blankCanvas() {
        int length = VANILLA_CANVAS_SIZE * VANILLA_CANVAS_SIZE;
        return new CanvasDocument(1, 1, VANILLA_RESOLUTION_SCALE,
                new int[length], new int[length], List.of(), List.of());
    }
}
