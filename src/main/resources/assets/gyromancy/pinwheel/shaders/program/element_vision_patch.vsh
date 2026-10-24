#veil:buffer veil:camera VeilCamera

layout(location = 0) in vec3 Position;
layout(location = 1) in vec3 InstancePos;
layout(location = 2) in float InstanceSize;
layout(location = 3) in vec4 Alphas0;
layout(location = 4) in vec4 Alphas1;
layout(location = 5) in float Alpha8;

uniform vec3 OriginMinusCamera;
uniform vec3 PlayerMinusCamera;
uniform float NearFadeStart;
uniform float NearFadeEnd;

out vec4 coverage0;
out vec4 coverage1;
out float coverage8;

void main() {
    vec3 world = OriginMinusCamera + InstancePos + Position * InstanceSize;
    gl_Position = VeilCamera.ProjMat * VeilCamera.ViewMat * vec4(world, 1.0);

    vec3 cellCenter = OriginMinusCamera + InstancePos;
    float distanceToPlayer = length(cellCenter - PlayerMinusCamera);
    float fade = 0.5 + 0.5 * clamp(
            (distanceToPlayer - NearFadeStart)
                    / max(NearFadeEnd - NearFadeStart, 0.001),
            0.0, 1.0);

    coverage0 = Alphas0 * fade;
    coverage1 = Alphas1 * fade;
    coverage8 = Alpha8 * fade;
}
