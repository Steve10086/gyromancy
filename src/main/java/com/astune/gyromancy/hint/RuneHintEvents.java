package com.astune.gyromancy.hint;

import com.astune.gyromancy.Gyromancy;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.fml.common.EventBusSubscriber;
import net.neoforged.neoforge.event.tick.PlayerTickEvent;

@EventBusSubscriber(modid = Gyromancy.MODID)
public final class RuneHintEvents {
    private RuneHintEvents() {}

    @SubscribeEvent
    static void onPlayerTick(PlayerTickEvent.Post event) {
        RuneHintState.refresh(event.getEntity());
    }
}
