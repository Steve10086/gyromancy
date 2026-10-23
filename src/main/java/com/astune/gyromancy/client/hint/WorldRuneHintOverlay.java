package com.astune.gyromancy.client.hint;

import com.astune.gyromancy.client.PaintCameraController;
import com.astune.gyromancy.hint.RuneHintState;
import net.minecraft.client.Minecraft;
import net.minecraft.network.chat.Component;
import net.neoforged.neoforge.client.event.RenderGuiEvent;

import java.util.List;

/** Presentation-only world overlay. */
public final class WorldRuneHintOverlay {
    private static final int CROSSHAIR_OFFSET = 8;

    private WorldRuneHintOverlay() {}

    public static void onRenderGui(RenderGuiEvent.Post event) {
        Minecraft minecraft = Minecraft.getInstance();
        if (minecraft.player == null || minecraft.options.hideGui) return;
        boolean painting = PaintCameraController.isActive();
        if (minecraft.screen != null && !painting) return;
        if (!RuneHintState.isEnabled(minecraft.player)) return;

        WorldRuneHintProvider.acquire(minecraft).ifPresent(data -> {
            List<Component> lines = RuneHintPresenter.world(data);
            if (lines.isEmpty()) return;
            int anchorX;
            int anchorY;
            if (painting) {
                anchorX = (int) (minecraft.mouseHandler.xpos()
                        * minecraft.getWindow().getGuiScaledWidth()
                        / Math.max(1.0, minecraft.getWindow().getScreenWidth()));
                anchorY = (int) (minecraft.mouseHandler.ypos()
                        * minecraft.getWindow().getGuiScaledHeight()
                        / Math.max(1.0, minecraft.getWindow().getScreenHeight()));
            } else {
                anchorX = minecraft.getWindow().getGuiScaledWidth() / 2 + CROSSHAIR_OFFSET;
                anchorY = minecraft.getWindow().getGuiScaledHeight() / 2 - CROSSHAIR_OFFSET;
            }
            event.getGuiGraphics().renderComponentTooltip(
                    minecraft.font, lines, anchorX, anchorY);
        });
    }
}
