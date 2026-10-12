package com.astune.gyromancy.entity.ball;

import com.astune.gyromancy.api.effect.MagicFusionContext;
import net.minecraft.world.phys.Vec3;

/** The fireball-to-huge-fireball fusion's source-specific data. */
public final class FireballFusionContext extends MagicFusionContext {
    private final FireballEntity fireball;
    private final int hugeFireballLevel;

    public FireballFusionContext(FireballEntity fireball, Vec3 position, int hugeFireballLevel) {
        super(fireball, position);
        this.fireball = fireball;
        this.hugeFireballLevel = hugeFireballLevel;
    }

    public FireballEntity fireball() {
        return fireball;
    }

    public int hugeFireballLevel() {
        return hugeFireballLevel;
    }
}
