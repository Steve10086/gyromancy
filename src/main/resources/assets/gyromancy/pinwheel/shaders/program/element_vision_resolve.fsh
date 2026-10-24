in vec2 texCoord;

uniform sampler2D DiffuseSampler0;
uniform sampler2D DiffuseSampler1;
uniform sampler2D DiffuseSampler2;

out vec4 fragColor;

const vec3 ELEMENT_COLORS[9] = vec3[9](
        vec3(0.659, 0.910, 0.753),
        vec3(1.000, 0.478, 0.200),
        vec3(0.310, 0.659, 0.910),
        vec3(0.690, 0.502, 0.314),
        vec3(1.000, 0.941, 0.753),
        vec3(0.541, 0.420, 0.878),
        vec3(0.435, 0.659, 0.863),
        vec3(0.878, 0.784, 0.416),
        vec3(0.643, 0.420, 1.000)
);

vec4 over(vec4 destination, vec3 color, float alpha) {
    return vec4(
            color * alpha + destination.rgb * (1.0 - alpha),
            alpha + destination.a * (1.0 - alpha));
}

void main() {
    vec4 c0 = texture(DiffuseSampler0, texCoord);
    vec4 c1 = texture(DiffuseSampler1, texCoord);
    vec4 c2 = texture(DiffuseSampler2, texCoord);

    vec4 result = vec4(0.0);
    result = over(result, ELEMENT_COLORS[0], c0.r);
    result = over(result, ELEMENT_COLORS[1], c0.g);
    result = over(result, ELEMENT_COLORS[2], c0.b);
    result = over(result, ELEMENT_COLORS[3], c0.a);
    result = over(result, ELEMENT_COLORS[4], c1.r);
    result = over(result, ELEMENT_COLORS[5], c1.g);
    result = over(result, ELEMENT_COLORS[6], c1.b);
    result = over(result, ELEMENT_COLORS[7], c1.a);
    result = over(result, ELEMENT_COLORS[8], c2.r);

    if (result.a > 0.6) {
        result *= 0.6 / result.a;
    }
    fragColor = result;
}
