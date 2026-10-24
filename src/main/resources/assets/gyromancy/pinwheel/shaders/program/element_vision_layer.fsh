in vec2 texCoord;

uniform sampler2D DiffuseSampler0;
uniform vec2 Direction;

out vec4 fragColor;

void main() {
    vec4 color = texture(DiffuseSampler0, texCoord) * 0.227027;
    color += (texture(DiffuseSampler0, texCoord + Direction * 1.3846)
            + texture(DiffuseSampler0, texCoord - Direction * 1.3846)) * 0.316216;
    color += (texture(DiffuseSampler0, texCoord + Direction * 3.2308)
            + texture(DiffuseSampler0, texCoord - Direction * 3.2308)) * 0.070270;
    fragColor = color;
}
