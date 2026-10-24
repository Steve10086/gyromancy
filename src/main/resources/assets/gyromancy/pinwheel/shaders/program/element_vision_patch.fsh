in vec2 patchUv;
in float patchAlpha;

uniform vec4 ElementColor;

out vec4 fragColor;

void main() {
    float radius = length(patchUv - 0.5) * 2.0;
    float soft = 1.0 - smoothstep(0.5 / 1.5, 1.0, radius);
    float alpha = patchAlpha * soft;
    if (alpha <= 0.001) {
        discard;
    }
    fragColor = vec4(ElementColor.rgb, alpha);
}
