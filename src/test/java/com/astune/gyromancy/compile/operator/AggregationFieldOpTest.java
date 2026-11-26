package com.astune.gyromancy.compile.operator;

import com.astune.gyromancy.api.element.ElementType;
import com.astune.gyromancy.api.field.CircularFieldShape;
import com.astune.gyromancy.api.field.RectangularFieldShape;
import com.astune.gyromancy.api.field.ShapeOrientation;
import com.astune.gyromancy.api.symbol.PixelPos;
import com.astune.gyromancy.api.symbol.PositionedGlyph;
import com.astune.gyromancy.api.symbol.SymbolRole;
import com.astune.gyromancy.array.compile.CompileResult;
import com.astune.gyromancy.array.compile.GroupNode;
import com.astune.gyromancy.array.compile.OpInput;
import com.astune.gyromancy.array.compile.SequenceNode;
import com.astune.gyromancy.symbol.IndexedCircleSymbol;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.UUID;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertInstanceOf;
import static org.junit.jupiter.api.Assertions.assertTrue;

class AggregationFieldOpTest {
    @Test
    void compilesWithEarthDrainAndSingleShapeAndRejectsExtras() {
        PositionedGlyph boundary = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, 1);
        OpInput.Rune earth = new OpInput.Rune(glyph("earth", SymbolRole.CENTER_SYMBOL, 2));
        OpInput.Rune drain = new OpInput.Rune(glyph("drain", SymbolRole.PARAMETER_RUNE, 3));
        OpInput.Op shape = new OpInput.Op(shapeOp(4));

        CompileResult<CompiledOp> valid = AggregationFieldOp.DEFINITION.compile(
                boundary, List.of(earth, drain), List.of(earth, drain, shape));
        CompileResult.Success<CompiledOp> success = assertInstanceOf(CompileResult.Success.class, valid);
        AggregationFieldOp op = assertInstanceOf(AggregationFieldOp.class, success.value());
        assertEquals(20.0, op.getCost().at(ElementType.EARTH), 1.0E-9);
        assertTrue(op.conditionalPayload().isEmpty());

        // Optional engaging rune attaches ElementConversionOp(EARTH).
        OpInput.Rune engaging = new OpInput.Rune(glyph("engaging", SymbolRole.PARAMETER_RUNE, 7));
        CompileResult<CompiledOp> withEngaging = AggregationFieldOp.DEFINITION.compile(
                boundary, List.of(earth, drain), List.of(earth, drain, engaging, shape));
        CompileResult.Success<CompiledOp> engagingSuccess =
                assertInstanceOf(CompileResult.Success.class, withEngaging);
        AggregationFieldOp engagingOp = assertInstanceOf(AggregationFieldOp.class, engagingSuccess.value());
        assertEquals(1, engagingOp.conditionalPayload().size());
        assertInstanceOf(ElementConversionOp.class, engagingOp.conditionalPayload().iterator().next());

        // Missing shape must fail.
        CompileResult<CompiledOp> missingShape = AggregationFieldOp.DEFINITION.compile(
                boundary, List.of(earth, drain), List.of(earth, drain));
        assertInstanceOf(CompileResult.Failure.class, missingShape);

        // Second shape must fail.
        CompileResult<CompiledOp> twoShapes = AggregationFieldOp.DEFINITION.compile(
                boundary, List.of(earth, drain), List.of(earth, drain, shape, new OpInput.Op(shapeOp(5))));
        assertInstanceOf(CompileResult.Failure.class, twoShapes);

        // Extra rune must fail.
        OpInput.Rune arrow = new OpInput.Rune(glyph("arrow", SymbolRole.PARAMETER_RUNE, 6));
        CompileResult<CompiledOp> extraRune = AggregationFieldOp.DEFINITION.compile(
                boundary, List.of(earth, drain), List.of(earth, drain, shape, arrow));
        assertInstanceOf(CompileResult.Failure.class, extraRune);
    }

    @Test
    void positionEfficiencyScalesLinearlyFromEdgeHalfToCenterOnePointFive() {
        RectangularFieldShape rect = new RectangularFieldShape(10.0F, 10.0F, 10.0F);
        CircularFieldShape circle = new CircularFieldShape(10.0F, 10.0F, 10.0F);
        Vec3 center = new Vec3(0.5, 0.5, 0.5);

        // Centre block (0,0,0) -> center (0.5, 0.5, 0.5) => normalized distance 0 => 1.5
        assertEquals(1.5, AggregationFieldWorkOp.positionEfficiency(
                rect, ShapeOrientation.IDENTITY, center, new BlockPos(0, 0, 0)), 1.0E-9);
        assertEquals(1.5, AggregationFieldWorkOp.positionEfficiency(
                circle, ShapeOrientation.IDENTITY, center, new BlockPos(0, 0, 0)), 1.0E-9);

        // Boundary block (5,0,0) -> distance 5 == radius 5 => normalized distance 1.0 => 0.5
        assertEquals(0.5, AggregationFieldWorkOp.positionEfficiency(
                rect, ShapeOrientation.IDENTITY, center, new BlockPos(5, 0, 0)), 1.0E-9);
        assertEquals(0.5, AggregationFieldWorkOp.positionEfficiency(
                circle, ShapeOrientation.IDENTITY, center, new BlockPos(5, 0, 0)), 1.0E-9);

        // Halfway block (2.5 offset -> approximate with radius 4 and offset 2)
        RectangularFieldShape rect8 = new RectangularFieldShape(8.0F, 8.0F, 8.0F);
        assertEquals(1.0, AggregationFieldWorkOp.positionEfficiency(
                rect8, ShapeOrientation.IDENTITY, center, new BlockPos(2, 0, 0)), 1.0E-9);
    }

    @Test
    void elementEfficiencyUsesFloorZeroPointOneAndScalesLogarithmically() {
        assertEquals(0.1, AggregationFieldWorkOp.elementEfficiency(0.0), 1.0E-9);
        assertEquals(0.1, AggregationFieldWorkOp.elementEfficiency(50.0), 1.0E-9);
        assertEquals(0.1, AggregationFieldWorkOp.elementEfficiency(-500.0), 1.0E-9);
        assertEquals(Math.log(1.5), AggregationFieldWorkOp.elementEfficiency(500.0), 1.0E-9);
        assertEquals(Math.log(2.0), AggregationFieldWorkOp.elementEfficiency(1000.0), 1.0E-9);
        assertEquals(Math.log(3.5), AggregationFieldWorkOp.elementEfficiency(2500.0), 1.0E-9);
    }

    @Test
    void expandChainInfersPrerequisiteInputsRecursivelyAndRespectsChainFlag() {
        List<AggregationFieldWorkOp.ChainRule<String>> rules = List.of(
                new AggregationFieldWorkOp.ChainRule<>("air", Optional.empty(), true),
                new AggregationFieldWorkOp.ChainRule<>("dirt", Optional.of("stone"), true),
                new AggregationFieldWorkOp.ChainRule<>("stone", Optional.of("deepslate"), true),
                new AggregationFieldWorkOp.ChainRule<>("deepslate", Optional.of("earth_crystal_seed"), true),
                new AggregationFieldWorkOp.ChainRule<>("obsidian", Optional.of("earth_crystal_seed"), false)
        );

        // Placing only earth_crystal_seed infers deepslate -> stone -> dirt, but NOT obsidian (chain=false).
        Set<String> fromSeed = AggregationFieldWorkOp.expandChain(Set.of("earth_crystal_seed"), rules);
        assertTrue(fromSeed.contains("earth_crystal_seed"));
        assertTrue(fromSeed.contains("deepslate"));
        assertTrue(fromSeed.contains("stone"));
        assertTrue(fromSeed.contains("dirt"));
        assertFalse(fromSeed.contains("obsidian"));

        // Placing only stone infers dirt, but not deepslate.
        Set<String> fromStone = AggregationFieldWorkOp.expandChain(Set.of("stone"), rules);
        assertTrue(fromStone.contains("stone"));
        assertTrue(fromStone.contains("dirt"));
        assertFalse(fromStone.contains("deepslate"));

        // Cyclic chain rules must terminate cleanly.
        List<AggregationFieldWorkOp.ChainRule<String>> cyclic = List.of(
                new AggregationFieldWorkOp.ChainRule<>("a", Optional.of("b"), true),
                new AggregationFieldWorkOp.ChainRule<>("b", Optional.of("a"), true)
        );
        assertEquals(Set.of("a", "b"), AggregationFieldWorkOp.expandChain(Set.of("a"), cyclic));
    }

    private static ShapeOp shapeOp(int idSeed) {
        PositionedGlyph boundary = glyph("circle_outer", SymbolRole.OUTER_CIRCLE, idSeed);
        OpInput.Rune fix = new OpInput.Rune(glyph("fix", SymbolRole.PARAMETER_RUNE, idSeed + 10));
        OpInput.Rune split = new OpInput.Rune(glyph("split", SymbolRole.PARAMETER_RUNE, idSeed + 20));
        OpInput.Op len = indexedSecretOp("circle_outer", idSeed + 30);
        OpInput.Op wid = indexedSecretOp(IndexedCircleSymbol.ONE.id().getPath(), idSeed + 40);
        OpInput.Op hei = indexedSecretOp(IndexedCircleSymbol.TWO.id().getPath(), idSeed + 50);
        CompileResult<CompiledOp> result = ShapeOp.DEFINITION.compile(
                boundary, List.of(fix), List.of(fix, split, len, wid, hei));
        CompileResult.Success<CompiledOp> success = assertInstanceOf(
                CompileResult.Success.class, result, () -> String.valueOf(result));
        return assertInstanceOf(ShapeOp.class, success.value());
    }

    private static OpInput.Op indexedSecretOp(String boundaryName, int idSeed) {
        PositionedGlyph boundary = glyph(boundaryName, SymbolRole.OUTER_CIRCLE, idSeed);
        OpInput.Rune secret = new OpInput.Rune(glyph("secret_text_3", SymbolRole.PARAMETER_RUNE, idSeed + 1));
        CompileResult<CompiledOp> result = SecretTextOp.DEFINITION.compile(
                boundary, List.of(secret), List.of(secret));
        CompileResult.Success<CompiledOp> success = assertInstanceOf(
                CompileResult.Success.class, result, () -> String.valueOf(result));
        return new OpInput.Op(success.value(), new GroupNode(boundary, new SequenceNode(List.of())));
    }

    private static PositionedGlyph glyph(String name, SymbolRole role, int id) {
        BlockPos pos = new BlockPos(0, 64, 0);
        return new PositionedGlyph(
                UUID.fromString("00000000-0000-0000-0000-" + String.format("%012d", id)),
                id,
                ResourceLocation.fromNamespaceAndPath("gyromancy", name),
                0.9F,
                role,
                new Vec3(0.0, 0.0, 1.0),
                1.0,
                1.0,
                pos,
                0.0,
                4.0,
                0.0,
                4.0,
                Set.of(new PixelPos(pos, Direction.UP, id, id, 0xFF00AA00)));
    }
}
