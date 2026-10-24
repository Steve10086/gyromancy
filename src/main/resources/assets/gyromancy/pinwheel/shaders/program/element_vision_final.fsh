in vec2 texCoord;

uniform sampler2D DiffuseSampler0;

out vec4 fragColor;

void main() {
    vec4 color = texture(DiffuseSampler0, texCoord);
    float alpha = color.a;
    if (alpha <= 0.001) {
        fragColor = vec4(0.0);
        return;
    }
    float scale = min(1.0, 0.6 / alpha);
    color *= scale;
    float glow = smoothstep(0.3, 0.6, color.a);
    color.rgb += color.rgb * glow * 1.2;
    fragColor = color;
}
