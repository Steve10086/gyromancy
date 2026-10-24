in vec2 texCoord;

uniform sampler2D DiffuseSampler0;

out vec4 fragColor;

void main() {
    fragColor = texture(DiffuseSampler0, texCoord);
}
