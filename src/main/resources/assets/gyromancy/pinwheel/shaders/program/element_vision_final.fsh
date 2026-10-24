in vec2 texCoord;

uniform sampler2D DiffuseSampler0;

out vec4 fragColor;

void main() {
    vec4 accumulated = texture(DiffuseSampler0, texCoord);
    float density = accumulated.a;
    if (density <= 0.0001) {
        fragColor = vec4(0.0);
        return;
    }

    float alpha = min(0.6, 1.0 - exp(-density * 1.5));
    vec3 color = accumulated.rgb / max(density, 0.0001);
    float glow = smoothstep(0.3, 0.6, alpha);
    color += color * glow * 1.2;
    fragColor = vec4(color * alpha, alpha);
}
