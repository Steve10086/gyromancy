in vec2 texCoord;

uniform sampler2D DiffuseSampler0;
uniform sampler2D DiffuseSampler1;
uniform sampler2D DiffuseSampler2;
uniform sampler2D RawSampler0;
uniform sampler2D RawSampler1;
uniform sampler2D RawSampler2;
uniform float StampRadius;
uniform vec2 InvSize;

layout(location = 0) out vec4 target0;
layout(location = 1) out vec4 target1;
layout(location = 2) out vec4 target2;

void main() {
    vec4 dilated0 = texture(DiffuseSampler0, texCoord);
    vec4 dilated1 = texture(DiffuseSampler1, texCoord);
    vec4 dilated2 = texture(DiffuseSampler2, texCoord);

    const int STEPS = 12;
    for (int ring = 1; ring <= 5; ring++) {
        if (float(ring) > StampRadius) {
            break;
        }
        float radius = float(ring);
        for (int i = 0; i < STEPS; i++) {
            float angle = 6.2831853 * float(i) / float(STEPS);
            vec2 direction = vec2(cos(angle), sin(angle));
            vec2 offset = direction * radius * InvSize;

            dilated0 = max(dilated0, texture(DiffuseSampler0, texCoord + offset));
            dilated1 = max(dilated1, texture(DiffuseSampler1, texCoord + offset));
            dilated2 = max(dilated2, texture(DiffuseSampler2, texCoord + offset));
        }
    }

    target0 = texture(RawSampler0, texCoord) * dilated0;
    target1 = texture(RawSampler1, texCoord) * dilated1;
    target2 = texture(RawSampler2, texCoord) * dilated2;
}
