#veil:buffer veil:camera VeilCamera

layout(location = 0) in vec3 Position;
layout(location = 1) in vec3 InstancePos;
layout(location = 2) in vec4 InstanceFade;

uniform vec3 OriginMinusCamera;
uniform float Time;
uniform float FadeTicks;

out vec2 patchUv;
out float patchAlpha;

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
    float size = InstanceFade.x;
    vec3 world = center
            + camRight * Position.x * size
            + camUp * Position.y * size;
    gl_Position = VeilCamera.ProjMat * VeilCamera.ViewMat * vec4(world, 1.0);
    patchUv = Position.xy + 0.5;
    float fade = clamp((Time - InstanceFade.y) / max(FadeTicks, 1.0), 0.0, 1.0);
    patchAlpha = mix(InstanceFade.z, InstanceFade.w, fade);
}
