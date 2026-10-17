package com.astune.gyromancy.client.wand;

import com.astune.gyromancy.wand.WandMenu;
import net.minecraft.network.chat.Component;
import net.minecraft.world.entity.player.Inventory;

/** The regular wand configuration screen without an elemental crystal socket. */
public final class CreativeWandScreen extends WandScreen {
    public CreativeWandScreen(WandMenu menu, Inventory inventory, Component title) {
        super(menu, inventory, title);
    }
}
