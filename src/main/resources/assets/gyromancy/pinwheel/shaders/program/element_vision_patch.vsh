#veil:buffer veil:camera VeilCamera

layout(location = 0) in vec3 Position;
layout(location = 1) in vec3 InstancePos;
layout(location = 2) in float InstanceSize;
layout(location = 3) in vec4 Alphas0;
layout(location = 4) in vec4 Alphas1;
layout(location = 5) in float Alpha8;

uniform vec3 OriginMinusCamera;

out vec4 coverage0;
out vec4 coverage1;
out float coverage8;

void main() {
    vec3 world = OriginMinusCamera + InstancePos + Position * InstanceSize;
    gl_Position = VeilCamera.ProjMat * VeilCamera.ViewMat * vec4(world, 1.0);
    coverage0 = Alphas0;
    coverage1 = Alphas1;
    coverage8 = Alpha8;
}
