in vec2 texCoord;

uniform sampler2D CurrentSampler;
uniform sampler2D PreviousSampler;
uniform float MixWeight;

out vec4 fragColor;

void main() {
    vec4 current = texture(CurrentSampler, texCoord);
    vec4 previous = texture(PreviousSampler, texCoord);
    fragColor = mix(previous, current, MixWeight);
}
