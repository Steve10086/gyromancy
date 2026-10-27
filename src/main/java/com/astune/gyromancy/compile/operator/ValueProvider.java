package com.astune.gyromancy.compile.operator;

/** A compiled structural node which exposes one numeric value. */
public interface ValueProvider {
    double provide();
}
