in vec2 texCoord;

uniform sampler2D DiffuseSampler0;
uniform sampler2D DiffuseSampler1;
uniform sampler2D DiffuseSampler2;
uniform float StampRadius;
uniform vec2 InvSize;

layout(location = 0) out vec4 target0;
layout(location = 1) out vec4 target1;
layout(location = 2) out vec4 target2;

void main() {
    vec4 eroded0 = step(vec4(0.0001), texture(DiffuseSampler0, texCoord));
    vec4 eroded1 = step(vec4(0.0001), texture(DiffuseSampler1, texCoord));
    vec4 eroded2 = step(vec4(0.0001), texture(DiffuseSampler2, texCoord));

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

            eroded0 = min(eroded0,
                    step(vec4(0.0001), texture(DiffuseSampler0, texCoord + offset)));
            eroded1 = min(eroded1,
                    step(vec4(0.0001), texture(DiffuseSampler1, texCoord + offset)));
            eroded2 = min(eroded2,
                    step(vec4(0.0001), texture(DiffuseSampler2, texCoord + offset)));
        }
    }

    target0 = eroded0;
    target1 = eroded1;
    target2 = eroded2;
}
