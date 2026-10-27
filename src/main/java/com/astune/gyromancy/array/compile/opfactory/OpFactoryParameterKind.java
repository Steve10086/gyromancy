package com.astune.gyromancy.array.compile.opfactory;

/** How one factory parameter consumes its bound input. */
public enum OpFactoryParameterKind {
    RUNE,
    SECRET_TEXT,
    SHAPE,
    VECTOR,
    POSITION,
    COMPILED,
    RAW_GROUP
}
