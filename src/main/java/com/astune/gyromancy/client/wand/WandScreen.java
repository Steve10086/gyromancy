package com.astune.gyromancy.client.wand;

import com.astune.gyromancy.wand.WandMenu;
import com.astune.gyromancy.client.ui.ScreenUiLayout;
import com.astune.gyromancy.ui.layout.UiLayout;
import com.astune.gyromancy.ui.layout.UiRect;
import com.mojang.blaze3d.platform.Lighting;
import com.mojang.blaze3d.vertex.PoseStack;
import com.mojang.math.Axis;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.renderer.texture.OverlayTexture;
import net.minecraft.client.resources.model.BakedModel;
import net.minecraft.client.gui.screens.inventory.AbstractContainerScreen;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.item.ItemDisplayContext;
import net.minecraft.world.item.ItemStack;

/** Wood-and-bronze wand configuration screen with a vertical center rail. */
public class WandScreen extends AbstractContainerScreen<WandMenu> {
    private static final UiLayout UI_LAYOUT = UiLayout.load("wand");
    private static final ResourceLocation BACKGROUND = ResourceLocation.parse(
            UI_LAYOUT.element("background").sprite());
    private static final ResourceLocation SLOT_LEFT = ResourceLocation.fromNamespaceAndPath(
            "gyromancy", "wand_slot_left");
    private static final ResourceLocation SLOT_RIGHT = ResourceLocation.fromNamespaceAndPath(
            "gyromancy", "wand_slot_right");
    private static final int BACKGROUND_SOURCE_WIDTH = 256;
    private static final int BACKGROUND_SOURCE_HEIGHT = 256;
    private static final float WAND_STATIC_ROTATION = 90.0f;
    private static final float WAND_MODEL_BASE_SCALE = 70.0f;
    private static final float PREVIEW_REFERENCE_SIZE = 72.0f;

    // The Blockbench model's geometry is centered at approximately
    // (-0.575..16, 8.25..11.975, 6.5..10) model pixels. These are the
    // corresponding offsets from the item's built-in 8,8,8 render origin.
    private static final float WAND_MODEL_PIVOT_X = -0.01796875f;
    private static final float WAND_MODEL_PIVOT_Y = 0.13203125f;
    private static final float WAND_MODEL_PIVOT_Z = 0.015625f;
    private static final int TEXT = 0xFFF4D7A2;
    private static final int MUTED_TEXT = 0xFFB88762;
    private static final int LINE = 0xFF9A654A;
    private static final int LINE_HIGHLIGHT = 0xFFC28A5C;
    private static final int MAGICAL = 0xFF6CC5B3;

    private float wandRotation = 0.0f;
    private final UiLayout layout = UI_LAYOUT;
    private final ScreenUiLayout ui;

    public WandScreen(WandMenu menu, Inventory inventory, Component title) {
        super(menu, inventory, title);
        imageWidth = WandMenu.screenWidth(menu.layout());
        imageHeight = WandMenu.screenHeight(menu.layout());
        ui = new ScreenUiLayout(this, "wand", imageWidth, imageHeight);
    }

    @Override
    public void render(GuiGraphics graphics, int mouseX, int mouseY, float partialTick) {
        super.render(graphics, mouseX, mouseY, partialTick);
        // AbstractContainerScreen updates hoveredSlot while rendering, but
        // NeoForge's replicated render method leaves tooltip dispatch to each
        // concrete container screen.
        renderTooltip(graphics, mouseX, mouseY);
    }

    @Override
    protected void renderBg(GuiGraphics graphics, float partialTick, int mouseX, int mouseY) {
        UiRect background = ui.bounds("background");
        graphics.blit(BACKGROUND, leftPos + background.x(), topPos + background.y(), 0, 0,
                background.width(), background.height(),
                BACKGROUND_SOURCE_WIDTH, BACKGROUND_SOURCE_HEIGHT);
        UiRect preview = ui.bounds("wand.preview");
        drawWandModel(graphics, leftPos + preview.x() + preview.width() / 2.0f,
                topPos + preview.y() + preview.height() / 2.0f,
                WAND_MODEL_BASE_SCALE * Math.min(preview.width(), preview.height())
                        / PREVIEW_REFERENCE_SIZE);
        renderWandSlotBackgrounds(graphics);
    }

    private void renderWandSlotBackgrounds(GuiGraphics graphics) {
        for (int slot = 0; slot < menu.layout().slotCount(); slot++) {
            for (int entry = 0; entry < menu.layout().slotCapacity(slot); entry++) {
                UiRect slotBounds = WandMenu.canvasSlotBounds(menu.layout(), slot, entry);
                boolean left = slotBounds.x() + slotBounds.width() / 2 < imageWidth / 2;
                ResourceLocation sprite = left ? SLOT_LEFT : SLOT_RIGHT;
                graphics.blitSprite(sprite, leftPos + slotBounds.x() - 1,
                        topPos + slotBounds.y() - 1,
                        slotBounds.width() + 1, slotBounds.height() + 1);
            }
        }
        if (menu.hasShardSlot()) {
            UiRect shard = ui.bounds("wand.shard");
            for (int i = 0; i < menu.shardSlotCount(); i++)
            graphics.blitSprite(SLOT_LEFT,
                    leftPos + WandMenu.shardSlotX(i) - 1,
                    topPos + shard.y() - 1,
                    shard.width() + 1, shard.height() + 1);
        }
    }

    private void drawWandModel(GuiGraphics graphics, float centerX, float centerY,
                               float modelScale) {
        ItemStack wand = menu.wandStack();
        if (wand.isEmpty()) return;

        PoseStack pose = graphics.pose();
        pose.pushPose();
        pose.translate(centerX, centerY, -20);
        wandRotation = (wandRotation + 1f) % 360;

        // Use a context without the model's display.gui transform. The wand
        // screen supplies its own orientation and pivot below.
        BakedModel model = minecraft.getItemRenderer().getModel(
                wand, minecraft.level, minecraft.player, 0);
        pose.translate(5.5f, 0f, 150.0f);
        pose.mulPose(Axis.YP.rotationDegrees(wandRotation));
        pose.mulPose(Axis.ZP.rotationDegrees(WAND_STATIC_ROTATION));
        pose.scale(modelScale, -modelScale, modelScale);
        pose.translate(-WAND_MODEL_PIVOT_X, -WAND_MODEL_PIVOT_Y, -WAND_MODEL_PIVOT_Z);
        boolean flatItem = !model.usesBlockLight();
        if (flatItem) {
            Lighting.setupForFlatItems();
        }
        minecraft.getItemRenderer().render(
                wand,
                ItemDisplayContext.NONE,
                false,
                pose,
                graphics.bufferSource(),
                15728880,
                OverlayTexture.NO_OVERLAY,
                model);
        graphics.flush();
        if (flatItem) {
            Lighting.setupFor3DItems();
        }
        pose.popPose();
    }

    @Override
    protected void renderLabels(GuiGraphics graphics, int mouseX, int mouseY) {
        UiLayout.Element titleElement = layout.element("wand.title");
        UiRect titleBounds = ui.bounds("wand.title");
        graphics.drawString(font, title,
                anchoredTextX(titleElement, titleBounds, font.width(title)), titleBounds.y(),
                layout.color("wand.title", TEXT), false);
        if (menu.hasShardSlot()) {
            UiLayout.Element shardLabel = layout.element("wand.shard.label");
            UiRect shardBounds = ui.bounds("wand.shard.label");
            Component shard = Component.translatable(shardLabel.text());
            graphics.drawString(font, shard,
                    anchoredTextX(shardLabel, shardBounds, font.width(shard)),
                    shardBounds.y(), layout.color("wand.shard.label", TEXT), false);
        }

        for (int slot = 0; slot < menu.layout().slotCount(); slot++) {
            String sideLabelId = "wand.plane." + slot + ".label";
            String sideOffsetId = "wand.plane." + slot + ".offset";
            UiLayout.Element planeLabelElement = layout.element(sideLabelId);
            UiRect planeLabelBounds = ui.bounds(sideLabelId);
            Component plane = Component.translatable(planeLabelElement.text(), slot + 1);
            int labelX = anchoredTextX(planeLabelElement, planeLabelBounds, font.width(plane));
            graphics.drawString(font, plane, labelX, planeLabelBounds.y(),
                    layout.color(sideLabelId, TEXT), false);
            String offset = String.format(java.util.Locale.ROOT, "%.1f", menu.layout().slotOffset(slot));
            UiLayout.Element offsetElement = layout.element(sideOffsetId);
            UiRect offsetBounds = ui.bounds(sideOffsetId);
            int offsetX = anchoredTextX(offsetElement, offsetBounds, font.width(offset));
            graphics.drawString(font, offset, offsetX, offsetBounds.y(),
                    layout.color(sideOffsetId, MAGICAL), false);
        }
    }

    private static int anchoredTextX(UiLayout.Element element, UiRect bounds, int textWidth) {
        String anchor = element.anchor() == null ? "top_left" : element.anchor().toLowerCase();
        if ("center".equals(anchor) || anchor.endsWith("_center")) {
            return bounds.x() + (bounds.width() - textWidth) / 2;
        }
        if (anchor.endsWith("_right")) return bounds.right() - textWidth;
        return bounds.x();
    }

    @Override
    public boolean isPauseScreen() {
        return false;
    }
}
