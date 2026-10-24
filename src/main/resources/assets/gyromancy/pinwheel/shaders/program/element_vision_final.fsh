in vec2 texCoord;

uniform sampler2D DiffuseSampler0;

out vec4 fragColor;

void main() {
    vec4 field = texture(DiffuseSampler0, texCoord);
    float alpha = field.a;
    if (alpha <= 0.0001) {
        fragColor = vec4(0.0);
        return;
    }

    vec3 color = field.rgb / alpha;
    float glow = smoothstep(0.3, 0.6, alpha);
    color += color * glow * 1.2;
    fragColor = vec4(color * alpha, alpha);
}
