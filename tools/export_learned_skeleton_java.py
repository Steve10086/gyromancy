"""Convert learned_skeleton/*.onnx into a single pure-Java binary weights.bin."""
import struct
from pathlib import Path

BASE = Path(__file__).resolve().parents[1] / "src/main/resources/assets/gyromancy/ml/learned_skeleton"


def read_varint(buf, pos):
    res, shift = 0, 0
    while True:
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7


def iter_fields(buf):
    pos, n = 0, len(buf)
    while pos < n:
        tag, pos = read_varint(buf, pos)
        field, wire = tag >> 3, tag & 7
        if wire == 0:
            val, pos = read_varint(buf, pos)
            yield field, wire, val
        elif wire == 1:
            yield field, wire, buf[pos:pos + 8]
            pos += 8
        elif wire == 2:
            ln, pos = read_varint(buf, pos)
            yield field, wire, buf[pos:pos + ln]
            pos += ln
        elif wire == 5:
            yield field, wire, buf[pos:pos + 4]
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type {wire}")


def parse_tensor(buf):
    dims, dtype, name, floats, raw = [], 0, "", [], b""
    for f, w, v in iter_fields(buf):
        if f == 1:
            if w == 0:
                dims.append(v)
            else:
                p = 0
                while p < len(v):
                    d, p = read_varint(v, p)
                    dims.append(d)
        elif f == 2:
            dtype = v
        elif f == 4:
            if w == 5:
                floats.append(struct.unpack("<f", v)[0])
            else:
                floats.extend(struct.unpack(f"<{len(v) // 4}f", v))
        elif f == 8:
            name = v.decode("utf-8")
        elif f == 9:
            raw = v
    if raw and dtype == 1:
        floats = list(struct.unpack(f"<{len(raw) // 4}f", raw))
    assert dtype == 1, f"Expected float32 for {name}, got dtype {dtype}"
    return name, dims, floats


def parse_node(buf):
    inputs, outputs, op_type, name = [], [], "", ""
    for f, w, v in iter_fields(buf):
        if f == 1:
            inputs.append(v.decode("utf-8"))
        elif f == 2:
            outputs.append(v.decode("utf-8"))
        elif f == 3:
            name = v.decode("utf-8")
        elif f == 4:
            op_type = v.decode("utf-8")
    return op_type, name, inputs, outputs


def load_onnx(path):
    data = path.read_bytes()
    graph = None
    for f, w, v in iter_fields(data):
        if f == 7:
            graph = v
            break
    inits = {}
    nodes = []
    for f, w, v in iter_fields(graph):
        if f == 1:
            nodes.append(parse_node(v))
        elif f == 5:
            name, dims, floats = parse_tensor(v)
            inits[name] = (dims, floats)
    return inits, nodes


def transpose_2d(dims, floats):
    rows, cols = dims
    out = [0.0] * (rows * cols)
    for r in range(rows):
        for c in range(cols):
            out[c * rows + r] = floats[r * cols + c]
    return [cols, rows], out


def resolve_matmul_weight_by_bias(nodes, inits, bias_name):
    """Find the MatMul initializer whose output feeds the Add node with bias_name."""
    add_inputs = None
    for op, _, ins, _ in nodes:
        if op == "Add" and bias_name in ins:
            add_inputs = ins
            break
    assert add_inputs is not None, f"No Add node using {bias_name}"
    other = [x for x in add_inputs if x != bias_name][0]
    for op, _, ins, outs in nodes:
        if op == "MatMul" and other in outs:
            for inp in ins:
                if inp in inits:
                    return inp
    raise AssertionError(f"Could not trace MatMul weight for {bias_name}")


def main():
    tensors = {}

    # 1. branch.onnx
    b_inits, _ = load_onnx(BASE / "branch.onnx")
    for k, (dims, vals) in b_inits.items():
        tensors["branch." + k.removeprefix("model.")] = (dims, vals)

    # 2. edge_encoder.onnx
    e_inits, _ = load_onnx(BASE / "edge_encoder.onnx")
    for k, (dims, vals) in e_inits.items():
        tensors["encoder." + k.removeprefix("model.")] = (dims, vals)

    # 3. edge_cost.onnx
    c_inits, c_nodes = load_onnx(BASE / "edge_cost.onnx")
    for idx in (0, 3, 5):
        bias_key = f"model.compare.{idx}.bias"
        w_key = resolve_matmul_weight_by_bias(c_nodes, c_inits, bias_key)
        tensors[f"edge_cost.compare.{idx}.weight"] = transpose_2d(*c_inits[w_key])
        tensors[f"edge_cost.compare.{idx}.bias"] = c_inits[bias_key]
    tensors["edge_cost.compare.1.weight"] = c_inits["model.compare.1.weight"]
    tensors["edge_cost.compare.1.bias"] = c_inits["model.compare.1.bias"]

    # 4. verifier.onnx
    v_inits, v_nodes = load_onnx(BASE / "verifier.onnx")
    tensors["verifier.cutoffs"] = v_inits["cutoffs"]
    for fold in range(5):
        for layer in ("edge.0", "update.0"):
            bias_key = f"models.{fold}.{layer}.bias"
            w_key = resolve_matmul_weight_by_bias(v_nodes, v_inits, bias_key)
            tensors[f"verifier.{fold}.{layer}.weight"] = transpose_2d(*v_inits[w_key])
            tensors[f"verifier.{fold}.{layer}.bias"] = v_inits[bias_key]
        for suffix in (
            "update.1.weight", "update.1.bias",
            "score.0.weight", "score.0.bias",
            "score.1.weight", "score.1.bias",
            "score.3.weight", "score.3.bias",
            "score.5.weight", "score.5.bias",
        ):
            tensors[f"verifier.{fold}.{suffix}"] = v_inits[f"models.{fold}.{suffix}"]

    out_path = BASE / "weights.bin"
    with out_path.open("wb") as f:
        f.write(b"GYML")
        f.write(struct.pack(">II", 1, len(tensors)))
        for name, (dims, vals) in sorted(tensors.items()):
            encoded = name.encode("utf-8")
            f.write(struct.pack(">H", len(encoded)))
            f.write(encoded)
            f.write(struct.pack(">I", len(dims)))
            for d in dims:
                f.write(struct.pack(">I", d))
            f.write(struct.pack(">I", len(vals)))
            f.write(struct.pack(f">{len(vals)}f", *vals))

    print(f"Exported {len(tensors)} tensors to {out_path} ({out_path.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
