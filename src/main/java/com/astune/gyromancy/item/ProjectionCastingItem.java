package com.astune.gyromancy.item;

/**
 * Marks items that keep an owned following projection canvas alive while the
 * item is being used.
 *
 * <p>Projections spawned by these items discard themselves as soon as their
 * owner stops using a {@code ProjectionCastingItem}, so releasing the item
 * cancels the summon.
 */
public interface ProjectionCastingItem {
}
