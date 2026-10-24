in vec2 texCoord;

uniform sampler2D DiffuseSampler0;
uniform sampler2D DiffuseSampler1;
uniform sampler2D DiffuseSampler2;
uniform sampler2D DiffuseDepthSampler;
uniform float RadiusScale;
uniform vec2 InvSize;
uniform float Proj22;
uniform float Proj32;

layout(location = 0) out vec4 target0;
layout(location = 1) out vec4 target1;
layout(location = 2) out vec4 target2;

float viewDistance() {
    float depth = texture(DiffuseDepthSampler, texCoord).r;
    float ndc = depth * 2.0 - 1.0;
    float denominator = ndc + Proj22;
    if (abs(denominator) < 0.00001) {
        denominator = 0.00001;
    }
    return max(abs(-Proj32 / denominator), 0.001);
}

void main() {
    float radius = max(RadiusScale / viewDistance(), 0.5);
    vec2 radiusUv = vec2(radius * InvSize.x, radius * InvSize.y);

    vec4 dilated0 = texture(DiffuseSampler0, texCoord);
    vec4 dilated1 = texture(DiffuseSampler1, texCoord);
    vec4 dilated2 = texture(DiffuseSampler2, texCoord);

    const int STEPS = 12;
    for (int i = 0; i < STEPS; i++) {
        float angle = 6.2831853 * float(i) / float(STEPS);
        vec2 direction = vec2(cos(angle), sin(angle));
        vec2 offset = direction * radiusUv;

        dilated0 = max(dilated0, texture(DiffuseSampler0, texCoord + offset));
        dilated1 = max(dilated1, texture(DiffuseSampler1, texCoord + offset));
        dilated2 = max(dilated2, texture(DiffuseSampler2, texCoord + offset));

        if (i % 2 == 0) {
            vec2 inner = offset * 0.5;
            dilated0 = max(dilated0, texture(DiffuseSampler0, texCoord + inner));
            dilated1 = max(dilated1, texture(DiffuseSampler1, texCoord + inner));
            dilated2 = max(dilated2, texture(DiffuseSampler2, texCoord + inner));
        }
    }

    target0 = dilated0;
    target1 = dilated1;
    target2 = dilated2;
}
