package com.astune.gyromancy.hint;

import com.astune.gyromancy.item.ElementResonanceGlassesItem;
import com.astune.gyromancy.registry.ModAttachments;
import net.minecraft.world.entity.EquipmentSlot;
import net.minecraft.world.entity.player.Player;

/** Player-data gate for every rune syntax hint surface. */
public final class RuneHintState {
    private RuneHintState() {}

    public static boolean isEnabled(Player player) {
        return player != null
                && player.getData(ModAttachments.RUNE_HINTS_ENABLED.get());
    }

    public static boolean isElementVisionEnabled(Player player) {
        return player != null
                && player.getData(ModAttachments.ELEMENT_VISION_ENABLED.get());
    }

    public static void refresh(Player player) {
        if (player == null) return;
        boolean enabled = player.getItemBySlot(EquipmentSlot.HEAD).getItem()
                instanceof ElementResonanceGlassesItem;
        if (player.getData(ModAttachments.RUNE_HINTS_ENABLED.get()) != enabled) {
            player.setData(ModAttachments.RUNE_HINTS_ENABLED.get(), enabled);
        }
        if (player.getData(ModAttachments.ELEMENT_VISION_ENABLED.get()) != enabled) {
            player.setData(ModAttachments.ELEMENT_VISION_ENABLED.get(), enabled);
        }
    }
}
