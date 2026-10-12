package com.astune.gyromancy.api.effect;

/**
 * An explicitly invoked transformation or combination event for magic
 * effects. Detection points own trigger timing and duplicate prevention.
 *
 * @param <C> the event-specific context supplied by the detection point
 */
@FunctionalInterface
public interface MagicFusionEvent<C extends MagicFusionContext> {
    void trigger(C context);
}
