in vec2 texCoord;

uniform sampler2D CurrentSampler;
uniform sampler2D HistorySampler;
uniform float CurrentWeight;
uniform vec2 InvSize;

out vec4 fragColor;

void main() {
    vec4 current = texture(CurrentSampler, texCoord);
    vec4 minimum = current;
    vec4 maximum = current;

    for (int y = -1; y <= 1; y++) {
        for (int x = -1; x <= 1; x++) {
            vec4 sampleColor = texture(CurrentSampler,
                    texCoord + vec2(float(x), float(y)) * InvSize);
            minimum = min(minimum, sampleColor);
            maximum = max(maximum, sampleColor);
        }
    }

    vec4 history = clamp(texture(HistorySampler, texCoord), minimum, maximum);
    fragColor = mix(history, current, CurrentWeight);
}
