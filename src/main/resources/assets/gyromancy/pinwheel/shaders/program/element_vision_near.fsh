in vec3 pointColor;
in float pointAlpha;

out vec4 fragColor;

void main() {
    if (pointAlpha < 0.01) {
        discard;
    }
    const float emissionStrength = 3.0;
    fragColor = vec4(pointColor * pointAlpha * emissionStrength, pointAlpha);
}
