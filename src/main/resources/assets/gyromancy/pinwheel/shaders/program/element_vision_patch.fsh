in vec2 splatUv;
in vec3 splatColor;
in float splatAlpha;

out vec4 fragColor;

void main() {
    float radius = length(splatUv - 0.5) * 2.0;
    if (radius >= 1.0) {
        discard;
    }
    float weight = exp(-3.5 * radius * radius);
    weight *= 1.0 - smoothstep(0.85, 1.0, radius);
    float density = splatAlpha * weight;
    if (density <= 0.0001) {
        discard;
    }
    fragColor = vec4(splatColor * density, density);
}
