#veil:buffer veil:camera VeilCamera

layout(location = 0) in vec3 Position;
layout(location = 1) in vec3 InstancePos;
layout(location = 2) in vec3 InstanceParams;
layout(location = 3) in vec3 InstanceColor;

uniform vec3 OriginMinusCamera;
uniform float Time;
uniform float FadeTicks;

out vec2 splatUv;
out vec3 splatColor;
out float splatAlpha;

void main() {
    vec3 center = OriginMinusCamera + InstancePos;
    vec3 camRight = vec3(
            VeilCamera.ViewMat[0][0],
            VeilCamera.ViewMat[1][0],
            VeilCamera.ViewMat[2][0]);
    vec3 camUp = vec3(
            VeilCamera.ViewMat[0][1],
            VeilCamera.ViewMat[1][1],
            VeilCamera.ViewMat[2][1]);

    float fadeCode = InstanceParams.z;
    float fadeWeight = 1.0;
    if (fadeCode > 0.0) {
        fadeWeight = clamp((Time - fadeCode) / max(FadeTicks, 1.0), 0.0, 1.0);
    } else if (fadeCode < 0.0) {
        fadeWeight = clamp(1.0 - (Time + fadeCode) / max(FadeTicks, 1.0), 0.0, 1.0);
    }

    float size = InstanceParams.x;
    vec3 world = center
            + camRight * Position.x * size
            + camUp * Position.y * size;
    gl_Position = VeilCamera.ProjMat * VeilCamera.ViewMat * vec4(world, 1.0);

    splatUv = Position.xy + 0.5;
    splatColor = InstanceColor;
    splatAlpha = InstanceParams.y * fadeWeight;
}
